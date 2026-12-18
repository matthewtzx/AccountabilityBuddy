"""Drive the guided /addtask, /edittask and /deletetask handlers step by step with fake updates."""
import asyncio
import itertools
from types import SimpleNamespace

import pytest
from telegram.ext import ConversationHandler

import bot as app
import storage
from conftest import CHAT, A, B, C, make_task
from test_bot import at

END = ConversationHandler.END


class Chat:
    def __init__(self, user_id=A, chat_type="supergroup"):
        self.user_id = user_id
        self.chat = SimpleNamespace(id=CHAT, type=chat_type)
        self.replies = []
        self.context = SimpleNamespace(user_data={}, args=[], bot=None)
        self._message_ids = itertools.count(1)
        self.last_message_id = None  # the bot's latest message, whose buttons a tap presses

    def _update(self, message=None, query=None):
        return SimpleNamespace(
            effective_chat=self.chat, effective_user=SimpleNamespace(id=self.user_id),
            message=message, effective_message=message or (query.message if query else None),
            callback_query=query,
        )

    def send(self, handler, text="", args=()):
        replies = self.replies

        async def reply_text(body, reply_markup=None, **_):
            replies.append((body, reply_markup))
            self.last_message_id = next(self._message_ids)
            return SimpleNamespace(message_id=self.last_message_id)

        message = SimpleNamespace(text=text, reply_text=reply_text)
        self.context.args = list(args)
        return asyncio.run(handler(self._update(message=message), self.context))

    def tap(self, handler, data):
        replies = self.replies
        answers = []

        async def answer(text=None, show_alert=False):
            answers.append(text)

        async def edit_message_text(body, reply_markup=None, **_):
            replies.append((body, reply_markup))

        async def edit_message_reply_markup(reply_markup=None, **_):
            replies.append(("<markup>", reply_markup))

        query = SimpleNamespace(
            data=data, answer=answer, edit_message_text=edit_message_text,
            edit_message_reply_markup=edit_message_reply_markup,
            message=SimpleNamespace(chat=self.chat, message_id=self.last_message_id),
        )
        state = asyncio.run(handler(self._update(query=query), self.context))
        self.answers = answers
        return state

    @property
    def last(self):
        return self.replies[-1][0]


@pytest.fixture(autouse=True)
def fixed_time(monkeypatch):
    monkeypatch.setattr(app, "now", lambda: at("2026-11-17", "10:00"))


def buttons(chat):
    """Callback data of every button on the bot's latest message."""
    return [button.callback_data for row in chat.replies[-1][1].inline_keyboard for button in row]


def labels(chat):
    return [button.text for row in chat.replies[-1][1].inline_keyboard for button in row]


def open_edit(chat, number=1):
    """/edittask, then tap the task's button (FR-24)."""
    assert chat.send(app.edit_task) == app.EDIT_PICK
    task_id = storage.get_task_by_number(CHAT, number)["id"]
    assert chat.tap(app.edit_pick, f"editpick:{task_id}") == app.EDIT_CHOICE


def reach_people_step(chat, name="x"):
    chat.send(app.add_task)
    chat.send(app.add_name, name)
    chat.tap(app.on_schedule_type, "schedule:interval")
    chat.send(app.add_schedule_value, "1")
    return chat.send(app.add_time, "21:00")


def test_create_every_day_task_tc05():
    chat = Chat()
    assert chat.send(app.add_task) == app.ADD_NAME
    assert chat.send(app.add_name, "Daily devo") == app.ADD_SCHEDULE_TYPE
    assert chat.tap(app.on_schedule_type, "schedule:interval") == app.ADD_SCHEDULE_VALUE
    assert chat.send(app.add_schedule_value, "0") == app.ADD_SCHEDULE_VALUE
    assert "e.g: 2" in chat.last
    assert chat.send(app.add_schedule_value, "1") == app.ADD_TIME
    assert "Asia/Singapore" in chat.last
    assert chat.send(app.add_time, "7pm") == app.ADD_TIME
    assert chat.send(app.add_time, "21:00") == app.ADD_PEOPLE
    assert labels(chat) == ["✅ Alice", "✅ Bob", "✅ Cara", "Done"]  # FR-06: everyone joined starts selected
    assert chat.tap(app.add_people, f"assign:{C}") == app.ADD_PEOPLE
    assert chat.tap(app.add_people, "assign:done") == END
    assert chat.last == (
        "✅ task created!\n\ntask #1: Daily devo\n"
        "schedule: every day at 21:00 (Asia/Singapore)\npeople involved: Alice, Bob"
    )
    assert storage.get_task(1)["last_reminded_date"] is None  # 21:00 is still ahead (FR-16)


def test_weekday_task_and_reminder_time_already_passed_tc06_tc22():
    chat = Chat()
    chat.send(app.add_task)
    chat.send(app.add_name, "Gym")
    chat.tap(app.on_schedule_type, "schedule:weekly")
    assert chat.send(app.add_schedule_value, "Mon Wed") == app.ADD_SCHEDULE_VALUE
    assert chat.send(app.add_schedule_value, "Mon, Wed, Fri") == app.ADD_TIME
    chat.send(app.add_time, "07:00")
    chat.tap(app.add_people, f"assign:{B}")
    chat.tap(app.add_people, "assign:done")
    assert "on Monday, Wednesday, Friday at 07:00" in chat.last
    assert "people involved: Alice, Cara" in chat.last
    assert storage.get_task(1)["last_reminded_date"] == "2026-11-17"


def test_at_least_one_person_tc11():
    chat = Chat()
    chat.send(app.add_task)
    chat.send(app.add_name, "x")
    chat.tap(app.on_schedule_type, "schedule:interval")
    chat.send(app.add_schedule_value, "1")
    chat.send(app.add_time, "21:00")
    for person in (A, B, C):  # untick everyone
        chat.tap(app.add_people, f"assign:{person}")
    assert chat.tap(app.add_people, "assign:done") == app.ADD_PEOPLE
    assert chat.answers == ["please select at least one person."]
    assert storage.active_tasks(CHAT) == []


def test_cancel_saves_nothing_tc12():
    chat = Chat()
    chat.send(app.add_task)
    chat.send(app.add_name, "x")
    assert chat.send(app.cancel) == END
    assert "nothing was saved" in chat.last and storage.active_tasks(CHAT) == []


def test_private_chat_is_refused():
    chat = Chat(chat_type="private")
    assert chat.send(app.add_task) == END
    assert "group" in chat.last


def test_edit_name_by_non_creator_tc33():
    make_task()
    chat = Chat(user_id=B)
    open_edit(chat)
    assert chat.tap(app.edit_choice, "edit:name") == app.EDIT_NAME
    assert chat.send(app.edit_name, "Evening devo") == END
    assert storage.get_task(1)["name"] == "Evening devo"
    assert "task updated" in chat.last


def test_edittask_ignores_numbers_and_says_when_no_tasks_tc46():
    task = make_task()
    for args in (["99"], ["1"]):
        chat = Chat()
        assert chat.send(app.edit_task, args=args) == app.EDIT_PICK  # buttons, no task opened
        assert buttons(chat) == [f"editpick:{task['id']}"]
        assert labels(chat) == ["#1 Daily devo"]
        assert "task_id" not in chat.context.user_data["drafts"][CHAT]
    storage.delete_task(task["id"])
    chat = Chat()
    assert chat.send(app.edit_task) is None
    assert chat.last == "there are no tasks to edit. use /addtask to create one."
    assert chat.replies[-1][1] is None


def test_edit_list_after_its_task_is_deleted_and_after_expiry_tc70():
    first, second = make_task("one"), make_task("two")
    chat = Chat()
    chat.send(app.edit_task)
    storage.delete_task(first["id"])
    assert chat.tap(app.edit_pick, f"editpick:{first['id']}") == app.EDIT_PICK
    assert chat.answers == [app.DELETED_TASK_TEXT]
    assert chat.tap(app.edit_pick, f"editpick:{second['id']}") == app.EDIT_CHOICE  # the rest still work

    chat = Chat()
    chat.send(app.edit_task)
    chat.context.user_data.clear()  # what the 15-minute timeout does
    assert chat.tap(app.edit_pick, f"editpick:{second['id']}") is None
    assert chat.answers == [app.STALE_BUTTON_TEXT]


def test_edit_cancel_tc45():
    make_task()
    chat = Chat()
    open_edit(chat)
    chat.tap(app.edit_choice, "edit:time")
    assert chat.send(app.cancel) == END
    assert chat.last == "editing cancelled. nothing was changed."


def test_edit_interval_restart_and_continue_tc44():
    make_task(interval_days=3, today="2026-11-16")
    make_task("second", interval_days=3, today="2026-11-16")
    for number, choice, start in ((1, "cycle:restart", "2026-11-17"), (2, "cycle:continue", "2026-11-16")):
        chat = Chat()
        open_edit(chat, number)
        chat.tap(app.edit_choice, "edit:schedule")
        chat.tap(app.on_schedule_type, "schedule:interval")
        assert chat.send(app.edit_schedule_value, "2") == app.EDIT_CYCLE
        assert chat.tap(app.edit_cycle, choice) == END
        task = storage.get_task_by_number(CHAT, number)
        assert (task["interval_days"], task["start_date"]) == (2, start)


def test_weekday_to_interval_starts_today_without_asking_tc47():
    make_task(schedule_type="weekly", interval_days=None, weekdays="0", today="2026-11-10")
    chat = Chat()
    open_edit(chat)
    chat.tap(app.edit_choice, "edit:schedule")
    chat.tap(app.on_schedule_type, "schedule:interval")
    assert chat.send(app.edit_schedule_value, "2") == END
    task = storage.get_task(1)
    assert (task["schedule_type"], task["start_date"], task["weekdays"]) == ("interval", "2026-11-17", None)


def test_edit_schedule_and_time_tc34():
    make_task(schedule_type="weekly", interval_days=None, weekdays="0", today="2026-11-10")
    chat = Chat()
    open_edit(chat)
    chat.tap(app.edit_choice, "edit:schedule")
    chat.tap(app.on_schedule_type, "schedule:weekly")
    assert chat.send(app.edit_schedule_value, "Tue, Thu") == END
    open_edit(chat)
    chat.tap(app.edit_choice, "edit:time")
    assert chat.send(app.edit_time, "9pm") == app.EDIT_TIME
    assert chat.send(app.edit_time, "22:00") == END
    assert "on Tuesday, Thursday at 22:00" in chat.last


def test_edit_people_tc35():
    make_task()
    chat = Chat()
    open_edit(chat)
    chat.tap(app.edit_choice, "edit:people")
    assert labels(chat) == ["✅ Alice", "✅ Bob", "☐ Cara", "Done"]  # only current people (TC-63)
    chat.tap(app.edit_people, f"assign:{C}")
    chat.tap(app.edit_people, f"assign:{B}")
    assert chat.tap(app.edit_people, "assign:done") == END
    assert storage.task_member_ids(1) == {A, C}


def test_delete_with_buttons_needs_yes_tc37_tc38():
    one, _, _ = make_task("one"), make_task("two"), make_task("three")
    chat = Chat(user_id=B)  # not the creator
    chat.send(app.delete_task)
    assert labels(chat) == ["#1 one", "#2 two", "#3 three"]
    chat.tap(app.confirm_delete, f"delete:pick:{one['id']}:{B}")
    assert chat.last == "delete task #1 (one)? its past completions are kept."
    assert buttons(chat) == [f"delete:yes:{one['id']}:{B}", f"delete:no:{one['id']}:{B}"]
    chat.tap(app.confirm_delete, f"delete:no:{one['id']}:{B}")
    assert "nothing was deleted" in chat.last and len(storage.active_tasks(CHAT)) == 3
    chat.send(app.delete_task)
    chat.tap(app.confirm_delete, f"delete:pick:{one['id']}:{B}")
    chat.tap(app.confirm_delete, f"delete:yes:{one['id']}:{B}")
    assert "was deleted" in chat.last
    assert [(t["task_number"], t["name"]) for t in storage.active_tasks(CHAT)] == [(1, "two"), (2, "three")]


def test_deletetask_with_no_tasks_tc39():
    chat = Chat()
    chat.send(app.delete_task)
    assert chat.last == "there are no tasks to delete."
    assert chat.replies[-1][1] is None


def test_deletetask_shows_buttons_and_a_number_never_deletes_tc64_tc69():
    tasks = [make_task("one"), make_task("two"), make_task("three")]
    for args in ((), ("2",)):
        chat = Chat()
        chat.send(app.delete_task, args=args)
        assert buttons(chat) == [f"delete:pick:{task['id']}:{A}" for task in tasks]
        assert len(storage.active_tasks(CHAT)) == 3


def test_delete_the_last_task_tc65():
    task = make_task()
    chat = Chat()
    chat.send(app.delete_task)
    chat.tap(app.confirm_delete, f"delete:pick:{task['id']}:{A}")
    chat.tap(app.confirm_delete, f"delete:yes:{task['id']}:{A}")
    assert storage.active_tasks(CHAT) == []
    chat.send(app.delete_task)
    assert chat.last == "there are no tasks to delete."


def test_only_the_sender_can_use_a_delete_list_tc67():
    task = make_task()
    alice, bob = Chat(user_id=A), Chat(user_id=B)
    alice.send(app.delete_task)
    bob.tap(app.confirm_delete, f"delete:pick:{task['id']}:{A}")
    assert bob.answers == [app.STALE_BUTTON_TEXT]
    alice.tap(app.confirm_delete, f"delete:pick:{task['id']}:{A}")
    bob.tap(app.confirm_delete, f"delete:yes:{task['id']}:{A}")
    assert bob.answers == [app.STALE_BUTTON_TEXT]
    assert len(storage.active_tasks(CHAT)) == 1
    alice.tap(app.confirm_delete, f"delete:no:{task['id']}:{A}")
    assert "nothing was deleted" in alice.last


def test_tapping_a_task_deleted_after_the_list_was_shown_tc68():
    first, second = make_task("one"), make_task("two")
    alice = Chat(user_id=A)
    alice.send(app.delete_task)
    storage.delete_task(first["id"])  # Bob deleted it from his own list
    alice.tap(app.confirm_delete, f"delete:pick:{first['id']}:{A}")
    assert alice.answers == [app.DELETED_TASK_TEXT]
    assert [(t["task_number"], t["name"]) for t in storage.active_tasks(CHAT)] == [(1, "two")]
    alice.tap(app.confirm_delete, f"delete:pick:{second['id']}:{A}")  # the list still works
    assert alice.last == "delete task #1 (two)? its past completions are kept."


def test_old_yes_no_buttons_have_expired():
    task = make_task()
    chat = Chat()
    chat.tap(app.confirm_delete, f"delete:yes:{task['id']}")
    assert chat.answers == [app.EXPIRED_DELETE_TEXT]
    assert len(storage.active_tasks(CHAT)) == 1


def test_everyone_is_preselected_tc60():
    chat = Chat()
    reach_people_step(chat)
    assert labels(chat) == ["✅ Alice", "✅ Bob", "✅ Cara", "Done"]
    assert chat.tap(app.add_people, "assign:done") == END
    assert "people involved: Alice, Bob, Cara" in chat.last


def test_untick_a_name_and_tick_it_again_tc61():
    chat = Chat()
    reach_people_step(chat)
    chat.tap(app.add_people, f"assign:{B}")
    assert labels(chat) == ["✅ Alice", "☐ Bob", "✅ Cara", "Done"]
    chat.tap(app.add_people, f"assign:{B}")
    chat.tap(app.add_people, f"assign:{C}")
    assert labels(chat) == ["✅ Alice", "✅ Bob", "☐ Cara", "Done"]
    chat.tap(app.add_people, "assign:done")
    assert storage.task_member_ids(1) == {A, B}


def test_member_who_joins_later_is_preselected_tc62():
    storage.join_member(CHAT, 42, "Dan", None)
    chat = Chat()
    reach_people_step(chat)
    assert "✅ Dan" in labels(chat)


def test_edit_people_cancel_keeps_people_tc63():
    make_task()
    chat = Chat()
    open_edit(chat)
    chat.tap(app.edit_choice, "edit:people")
    assert labels(chat) == ["✅ Alice", "✅ Bob", "☐ Cara", "Done"]
    chat.send(app.cancel)
    assert storage.task_member_ids(1) == {A, B}


def test_join_confirms_by_name_tc02():
    chat = Chat(user_id=42)
    chat.context.user_data = {}

    async def go():
        update = chat._update(message=SimpleNamespace(reply_text=None))
        update.effective_user = SimpleNamespace(id=42, full_name="Dan", username="dan")
        replies = []

        async def reply_text(body, **_):
            replies.append(body)

        update.message.reply_text = reply_text
        await app.join(update, chat.context)
        await app.join(update, chat.context)
        return replies

    replies = asyncio.run(go())
    assert replies[0] == "✅ Dan can now be selected for tasks in this chat."
    assert "already joined" in replies[1]
    assert [m["user_id"] for m in storage.list_members(CHAT)].count(42) == 1
