"""
send_mcq.py

Telegram quiz bot for the MCQ_BANK in mcq_bank.py.

Features
--------
- No fixed CHAT_ID. Any user/chat can use /send_questions.
- Shows an inline menu containing previous exams, chapters, units, and all questions.
- Sends native Telegram quiz polls (sendPoll), not ordinary question messages.
- When "All questions" is selected, previous-exam questions are sent first.
- Sends a heading before every selected group:
    "The following # questions are from ..."
- Handles Telegram poll length limits without splitting a question into many messages:
    * question <= 300 chars
    * option <= 100 chars
    * for unusually long content, the full text is placed in the poll description
      and compact option labels A/B/C/D are used where needed.
- Skips records that cannot be made into a real quiz because they do not have
  enough usable options or a known correct answer.
- Uses long polling (getUpdates) and callback buttons.
- Supports multiple users/chats concurrently.
- /stop_questions stops the active sending job for that chat.
- Includes Telegram 429 retry handling and conservative per-chat pacing.

Keep this file in the SAME folder as mcq_bank.py.

Recommended token setup (PowerShell):
    $env:TELEGRAM_BOT_TOKEN="YOUR_NEW_TOKEN"
    python send_mcq.py

Do not hard-code a bot token into a file you may share.
"""

from __future__ import annotations

try:
    import truststore  # type: ignore
    truststore.inject_into_ssl()
    TRUSTSTORE_STATUS = "native trust store (truststore)"
except ImportError:
    TRUSTSTORE_STATUS = "Python default trust store"

import json
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from typing import Any, Callable

from mcq_bank import MCQ_BANK


BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

# Shared channel/group protection:
# - In this chat only ADMIN_USER_ID may run commands or press the quiz menu buttons.
# - In PRIVATE chats every user may use the bot normally.
CHANNEL_ID = -1001177929764
ADMIN_USER_ID = 5782121356

ARABIC_NOT_AUTHORIZED = (
    "عذراً، هذه الأزرار متاحة فقط للمشرف داخل القناة. "
    "يمكنك مراسلة البوت على الخاص واستخدام /send_questions لإرسال الأسئلة لنفسك."
)

PRIVATE_CHAT_DELAY = 1.10
GROUP_CHAT_DELAY = 3.10
GLOBAL_MIN_SEND_GAP = 0.04

REQUEST_TIMEOUT = 35
LONG_POLL_TIMEOUT = 50
MAX_RETRIES = 6

POLL_QUESTION_LIMIT = 300
POLL_OPTION_LIMIT = 100
POLL_DESCRIPTION_LIMIT = 1024

SILENT_QUIZZES = True


EXAM_SOURCES = {
    "Final-Abood.pdf",
    "حل اختبار عبد الملك النهائي.pdf",
    "quations MCQ project managemant-1.pdf",
    "unit-iv-mcq.pdf",
}


def _source_is(name: str) -> Callable[[dict[str, Any]], bool]:
    return lambda q: q.get("source_file") == name


def _section_starts(prefix: str) -> Callable[[dict[str, Any]], bool]:
    p = prefix.lower()
    return lambda q: str(q.get("section") or "").lower().startswith(p)


def _source_and_section(source: str, section: str) -> Callable[[dict[str, Any]], bool]:
    return lambda q: (
        q.get("source_file") == source and str(q.get("section") or "") == section
    )


def _is_previous_exam(q: dict[str, Any]) -> bool:
    return q.get("source_file") in EXAM_SOURCES


def _is_handwritten_review(q: dict[str, Any]) -> bool:
    return q.get("source_file") in {
        "IMG_20250928_190909.jpg",
        "IMG_20250928_190929.jpg",
    }


GROUPS: "OrderedDict[str, dict[str, Any]]" = OrderedDict(
    [
        (
            "exam_all",
            {
                "label": "🎓 Previous exams — all",
                "predicate": _is_previous_exam,
                "heading": lambda n: (
                    f"The following {n} questions are from previous exams "
                    f"(mid and final)."
                ),
            },
        ),
        (
            "exam_first",
            {
                "label": "📝 First Exam sets",
                "predicate": _section_starts("First exam"),
                "heading": lambda n: (
                    f"The following {n} questions are from previous First Exam sets."
                ),
            },
        ),
        (
            "exam_second",
            {
                "label": "📝 Second Exam sets",
                "predicate": _section_starts("Second exam"),
                "heading": lambda n: (
                    f"The following {n} questions are from previous Second Exam sets."
                ),
            },
        ),
        (
            "exam_final_abood",
            {
                "label": "✅ Final Exam — Abood",
                "predicate": _source_is("Final-Abood.pdf"),
                "heading": lambda n: (
                    f"The following {n} questions are from the previous Final Exam — Abood."
                ),
            },
        ),
        (
            "exam_final_abdulmalik",
            {
                "label": "✅ Final Exam — Abdul Malik",
                "predicate": _source_is("حل اختبار عبد الملك النهائي.pdf"),
                "heading": lambda n: (
                    f"The following {n} questions are from the previous Final Exam — Abdul Malik."
                ),
            },
        ),
        (
            "exam_2015",
            {
                "label": "📄 Previous Exam — 2015",
                "predicate": _source_is("unit-iv-mcq.pdf"),
                "heading": lambda n: (
                    f"The following {n} questions are from the previous 2015 exam."
                ),
            },
        ),
        (
            "chapter_4",
            {
                "label": "Chapter 4",
                "predicate": _source_is("Chapter 4 MCQs.pdf"),
                "heading": lambda n: f"The following {n} questions are from Chapter 4.",
            },
        ),
        (
            "chapter_5",
            {
                "label": "Chapter 5",
                "predicate": _source_is("Chapter 5 MCQs.pdf"),
                "heading": lambda n: f"The following {n} questions are from Chapter 5.",
            },
        ),
        (
            "chapter_6",
            {
                "label": "Chapter 6",
                "predicate": _source_is("Chapter 6 MCQs.pdf"),
                "heading": lambda n: f"The following {n} questions are from Chapter 6.",
            },
        ),
        (
            "chapter_7",
            {
                "label": "Chapter 7",
                "predicate": _source_is("Chapter 7 MCQs.pdf"),
                "heading": lambda n: f"The following {n} questions are from Chapter 7.",
            },
        ),
        (
            "chapter_8",
            {
                "label": "Chapter 8",
                "predicate": _source_is("Chapter 8 MCQs.pdf"),
                "heading": lambda n: f"The following {n} questions are from Chapter 8.",
            },
        ),
        (
            "chapter_9",
            {
                "label": "Chapter 9",
                "predicate": _source_is("Chapter 9 MCQs.pdf"),
                "heading": lambda n: f"The following {n} questions are from Chapter 9.",
            },
        ),
        (
            "chapter_10",
            {
                "label": "Chapter 10",
                "predicate": _source_is("chpter 10 MCQ with answers.pdf"),
                "heading": lambda n: f"The following {n} questions are from Chapter 10.",
            },
        ),
        (
            "unit_1",
            {
                "label": "Unit 1",
                "predicate": _source_and_section("60_MCQ-_PM.pdf", "UNIT-1"),
                "heading": lambda n: f"The following {n} questions are from Unit 1.",
            },
        ),
        (
            "unit_2",
            {
                "label": "Unit 2",
                "predicate": _source_and_section("60_MCQ-_PM.pdf", "UNIT-2"),
                "heading": lambda n: f"The following {n} questions are from Unit 2.",
            },
        ),
        (
            "unit_3",
            {
                "label": "Unit 3",
                "predicate": _source_and_section("60_MCQ-_PM.pdf", "UNIT-3"),
                "heading": lambda n: f"The following {n} questions are from Unit 3.",
            },
        ),
        (
            "unit_4",
            {
                "label": "Unit 4",
                "predicate": _source_and_section("60_MCQ-_PM.pdf", "UNIT-4"),
                "heading": lambda n: f"The following {n} questions are from Unit 4.",
            },
        ),
        (
            "handwritten",
            {
                "label": "✍️ Handwritten review",
                "predicate": _is_handwritten_review,
                "heading": lambda n: (
                    f"The following {n} questions are from the handwritten review notes."
                ),
            },
        ),
    ]
)

ALL_SEQUENCE = [
    "exam_all",
    "chapter_4",
    "chapter_5",
    "chapter_6",
    "chapter_7",
    "chapter_8",
    "chapter_9",
    "chapter_10",
    "unit_1",
    "unit_2",
    "unit_3",
    "unit_4",
    "handwritten",
]


def clean_text(value: Any) -> str:
    text = "" if value is None else str(value)
    return " ".join(text.replace("\r", " ").replace("\n", " ").split()).strip()


def trim(text: str, limit: int) -> str:
    text = clean_text(text)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def ordered_options(q: dict[str, Any]) -> list[tuple[str, str]]:
    options = q.get("options") or {}
    if not isinstance(options, dict):
        return []

    result: list[tuple[str, str]] = []
    for letter, text in options.items():
        letter_s = clean_text(letter).upper()
        text_s = clean_text(text)
        if letter_s and text_s:
            result.append((letter_s, text_s))
    return result


def quiz_problem(q: dict[str, Any]) -> str | None:
    question = clean_text(q.get("question"))
    options = ordered_options(q)
    answers = [clean_text(x).upper() for x in (q.get("answer_letters") or [])]

    if not question:
        return "empty question"
    if len(options) < 2:
        return "fewer than two usable options"
    if len(options) > 12:
        return "more than twelve options"
    if not answers:
        return "no known answer"

    letters = [letter for letter, _ in options]
    valid_answers = [a for a in answers if a in letters]
    if not valid_answers:
        return "answer does not match available options"

    return None


def build_poll_payload(q: dict[str, Any], chat_id: int | str) -> dict[str, Any]:
    problem = quiz_problem(q)
    if problem:
        raise ValueError(problem)

    full_question = clean_text(q["question"])
    options = ordered_options(q)
    letters = [letter for letter, _ in options]
    answer_letters = [
        clean_text(x).upper()
        for x in (q.get("answer_letters") or [])
        if clean_text(x).upper() in letters
    ]

    long_question = len(full_question) > POLL_QUESTION_LIMIT
    long_option = any(len(text) > POLL_OPTION_LIMIT for _, text in options)

    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "type": "quiz",
        "is_anonymous": True,
        "question": trim(full_question, POLL_QUESTION_LIMIT),
        "correct_option_ids": sorted(
            {letters.index(letter) for letter in answer_letters}
        ),
        "allows_multiple_answers": len(set(answer_letters)) > 1,
        "disable_notification": SILENT_QUIZZES,
    }

    if long_option:
        payload["options"] = [{"text": letter} for letter, _ in options]
        description = full_question + "\n\n" + "\n".join(
            f"{letter}) {text}" for letter, text in options
        )
        payload["description"] = trim(description, POLL_DESCRIPTION_LIMIT)
    else:
        payload["options"] = [{"text": text} for _, text in options]
        if long_question:
            payload["description"] = trim(full_question, POLL_DESCRIPTION_LIMIT)

    return payload


def questions_for_group(group_key: str) -> tuple[list[dict[str, Any]], int]:
    spec = GROUPS[group_key]
    predicate = spec["predicate"]

    selected = [q for q in MCQ_BANK if predicate(q)]
    ready = [q for q in selected if quiz_problem(q) is None]
    skipped = len(selected) - len(ready)
    return ready, skipped


_send_rate_lock = threading.Lock()
_last_send_time = 0.0


def _global_send_slot() -> None:
    global _last_send_time

    with _send_rate_lock:
        now = time.monotonic()
        wait_for = GLOBAL_MIN_SEND_GAP - (now - _last_send_time)
        if wait_for > 0:
            time.sleep(wait_for)
        _last_send_time = time.monotonic()


def telegram_call(
    method: str,
    payload: dict[str, Any] | None = None,
    *,
    request_timeout: int | None = None,
    is_outgoing_message: bool = False,
) -> Any:
    if not BOT_TOKEN:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN is not set. "
            "Set it in your environment before starting the bot."
        )

    if is_outgoing_message:
        _global_send_slot()

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    raw = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    timeout = request_timeout or REQUEST_TIMEOUT
    attempt = 0

    while True:
        attempt += 1
        request = urllib.request.Request(
            url,
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8"))

            if not data.get("ok"):
                raise RuntimeError(
                    f"Telegram API error in {method}: {data.get('description', data)}"
                )

            return data.get("result")

        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                error_data = json.loads(body)
            except Exception:
                error_data = {}

            if exc.code == 429:
                retry_after = error_data.get("parameters", {}).get("retry_after", 2)
                retry_after = max(float(retry_after), 1.0)
                print(
                    f"Telegram rate limit (429) in {method}; "
                    f"waiting {retry_after:.1f}s..."
                )
                time.sleep(retry_after + 0.25)
                continue

            description = error_data.get("description") or body or str(exc)
            raise RuntimeError(
                f"Telegram HTTP {exc.code} in {method}: {description}"
            ) from exc

        except urllib.error.URLError as exc:
            message = str(exc)
            if (
                "CERTIFICATE_VERIFY_FAILED" in message
                or isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError)
            ):
                raise RuntimeError(
                    "TLS certificate verification failed. "
                    "Install/use truststore or fix the Windows/proxy certificate chain. "
                    f"Original error: {exc}"
                ) from exc

            if attempt >= MAX_RETRIES:
                raise RuntimeError(
                    f"Network error in {method} after {attempt} attempts: {exc}"
                ) from exc

            delay = min(2 ** attempt, 30)
            print(f"Network error in {method}: {exc}. Retrying in {delay}s...")
            time.sleep(delay)


def send_message(
    chat_id: int | str,
    text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    disable_notification: bool = False,
) -> Any:
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "disable_notification": disable_notification,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup

    return telegram_call("sendMessage", payload, is_outgoing_message=True)


def send_quiz(chat_id: int | str, q: dict[str, Any]) -> Any:
    payload = build_poll_payload(q, chat_id)
    return telegram_call("sendPoll", payload, is_outgoing_message=True)


def answer_callback_query(
    callback_query_id: str,
    text: str | None = None,
    *,
    show_alert: bool = False,
) -> Any:
    payload: dict[str, Any] = {
        "callback_query_id": callback_query_id,
        "show_alert": show_alert,
    }
    if text:
        payload["text"] = text

    return telegram_call("answerCallbackQuery", payload)


def button(text: str, data: str) -> dict[str, str]:
    return {"text": text, "callback_data": data}


def build_menu() -> dict[str, Any]:
    rows: list[list[dict[str, str]]] = [
        [button("📚 All questions — exams first", "set:all")],
        [button(GROUPS["exam_all"]["label"], "set:exam_all")],
        [
            button(GROUPS["exam_first"]["label"], "set:exam_first"),
            button(GROUPS["exam_second"]["label"], "set:exam_second"),
        ],
        [
            button(GROUPS["exam_final_abood"]["label"], "set:exam_final_abood"),
            button(
                GROUPS["exam_final_abdulmalik"]["label"],
                "set:exam_final_abdulmalik",
            ),
        ],
        [button(GROUPS["exam_2015"]["label"], "set:exam_2015")],
        [
            button("Chapter 4", "set:chapter_4"),
            button("Chapter 5", "set:chapter_5"),
        ],
        [
            button("Chapter 6", "set:chapter_6"),
            button("Chapter 7", "set:chapter_7"),
        ],
        [
            button("Chapter 8", "set:chapter_8"),
            button("Chapter 9", "set:chapter_9"),
        ],
        [button("Chapter 10", "set:chapter_10")],
        [
            button("Unit 1", "set:unit_1"),
            button("Unit 2", "set:unit_2"),
        ],
        [
            button("Unit 3", "set:unit_3"),
            button("Unit 4", "set:unit_4"),
        ],
        [button(GROUPS["handwritten"]["label"], "set:handwritten")],
    ]
    return {"inline_keyboard": rows}


def send_menu(chat_id: int | str) -> None:
    send_message(
        chat_id,
        (
            "Choose the questions you want.\n\n"
            "Previous exams are listed first. "
            "All questions are sent as native Telegram quizzes."
        ),
        reply_markup=build_menu(),
    )


_jobs_lock = threading.Lock()
_active_jobs: dict[int | str, dict[str, Any]] = {}


def chat_delay(chat_type: str) -> float:
    if chat_type in {"group", "supergroup"}:
        return GROUP_CHAT_DELAY
    return PRIVATE_CHAT_DELAY


def _job_is_active(chat_id: int | str) -> bool:
    with _jobs_lock:
        return chat_id in _active_jobs


def stop_job(chat_id: int | str) -> bool:
    with _jobs_lock:
        job = _active_jobs.get(chat_id)
        if not job:
            return False
        job["stop_event"].set()
        return True


def _append_skip_note(heading: str, skipped: int) -> str:
    if not skipped:
        return heading

    return (
        heading
        + f"\n\n{skipped} incomplete/answerless record"
        + (" was" if skipped == 1 else "s were")
        + " skipped because a Telegram quiz needs usable options and a known answer."
    )


def send_one_group(
    chat_id: int | str,
    chat_type: str,
    group_key: str,
    stop_event: threading.Event,
) -> tuple[int, int]:
    questions, skipped = questions_for_group(group_key)
    spec = GROUPS[group_key]

    if not questions:
        send_message(
            chat_id,
            f"No quiz-ready questions were found for {spec['label']}.",
        )
        return 0, skipped

    heading = spec["heading"](len(questions))
    send_message(chat_id, _append_skip_note(heading, skipped))

    delay = chat_delay(chat_type)
    sent = 0

    for q in questions:
        if stop_event.is_set():
            break

        try:
            send_quiz(chat_id, q)
            sent += 1
            print(
                f"[chat {chat_id}] {group_key}: sent {q.get('id')} "
                f"({sent}/{len(questions)})"
            )
        except Exception as exc:
            print(
                f"[chat {chat_id}] Could not send {q.get('id')}: {exc}",
                file=sys.stderr,
            )

        if stop_event.wait(delay):
            break

    return sent, skipped


def question_job(
    chat_id: int | str,
    chat_type: str,
    selection: str,
    stop_event: threading.Event,
) -> None:
    total_sent = 0

    try:
        if selection == "all":
            for group_key in ALL_SEQUENCE:
                if stop_event.is_set():
                    break

                sent, _ = send_one_group(
                    chat_id, chat_type, group_key, stop_event
                )
                total_sent += sent
        else:
            sent, _ = send_one_group(
                chat_id, chat_type, selection, stop_event
            )
            total_sent += sent

        if stop_event.is_set():
            send_message(
                chat_id,
                f"⏹ Question sending stopped. {total_sent} quizzes were sent.",
            )
        else:
            send_message(
                chat_id,
                f"✅ Finished. {total_sent} quizzes were sent.",
                disable_notification=True,
            )

    except Exception as exc:
        print(f"[chat {chat_id}] Job error: {exc}", file=sys.stderr)
        try:
            send_message(
                chat_id,
                "The quiz job stopped because of an error.\n"
                f"{type(exc).__name__}: {exc}",
            )
        except Exception:
            pass

    finally:
        with _jobs_lock:
            current = _active_jobs.get(chat_id)
            if current and current.get("stop_event") is stop_event:
                _active_jobs.pop(chat_id, None)


def start_job(
    chat_id: int | str,
    chat_type: str,
    selection: str,
) -> bool:
    with _jobs_lock:
        if chat_id in _active_jobs:
            return False

        stop_event = threading.Event()
        thread = threading.Thread(
            target=question_job,
            args=(chat_id, chat_type, selection, stop_event),
            daemon=True,
            name=f"quiz-job-{chat_id}",
        )
        _active_jobs[chat_id] = {
            "thread": thread,
            "stop_event": stop_event,
            "selection": selection,
        }
        thread.start()
        return True


def _numeric_chat_id(chat_id: Any) -> int | None:
    try:
        return int(chat_id)
    except (TypeError, ValueError):
        return None


def _sender_user_id(obj: dict[str, Any]) -> int | None:
    sender = obj.get("from") or {}
    try:
        return int(sender.get("id"))
    except (TypeError, ValueError):
        return None


def is_private_chat(chat_type: str) -> bool:
    return chat_type == "private"


def is_authorized_action(
    chat_id: Any,
    chat_type: str,
    user_id: int | None,
    *,
    is_button: bool = False,
) -> bool:
    """
    Access rules:
    1. Private chat: every user is allowed.
    2. Configured broadcast channel:
       - channel commands may show the menu, because channel posts do not
         reliably expose the human admin's user ID;
       - inline-button presses are allowed only for ADMIN_USER_ID, because
         CallbackQuery.from identifies the user who pressed the button.
    3. Configured group/supergroup: commands and buttons are allowed only for
       ADMIN_USER_ID.
    4. Other shared chats are disabled.
    """
    if is_private_chat(chat_type):
        return True

    numeric_chat_id = _numeric_chat_id(chat_id)
    if numeric_chat_id != CHANNEL_ID:
        return False

    if chat_type == "channel" and not is_button:
        return True

    return user_id == ADMIN_USER_ID


def handle_message(message: dict[str, Any]) -> None:
    text = str(message.get("text") or "").strip()
    if not text:
        return

    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    chat_type = str(chat.get("type") or "private")
    user_id = _sender_user_id(message)

    if chat_id is None:
        return

    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()

    # Private chats are open to everyone.
    # In the configured shared chat, only the configured admin may control
    # the bot. Other shared chats are intentionally disabled.
    if command in {"/start", "/send_questions", "/stop_questions"}:
        if not is_authorized_action(chat_id, chat_type, user_id):
            # A normal command has no Telegram "popup" mechanism like a
            # callback button does. Avoid posting an error message into the
            # shared channel/group. Button presses are handled below with an
            # Arabic popup/alert.
            if is_private_chat(chat_type):
                send_message(chat_id, ARABIC_NOT_AUTHORIZED)
            return

    if command in {"/start", "/send_questions"}:
        send_menu(chat_id)
        return

    if command == "/stop_questions":
        if stop_job(chat_id):
            send_message(
                chat_id,
                "⏹ Stop requested. The current quiz sequence will end shortly.",
            )
        else:
            send_message(chat_id, "There is no active quiz sequence in this chat.")
        return

    if command.startswith("/") and is_private_chat(chat_type):
        send_message(
            chat_id,
            "Use /send_questions to choose a question set, "
            "or /stop_questions to stop an active set.",
        )

def handle_callback(callback: dict[str, Any]) -> None:
    callback_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")

    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    chat_type = str(chat.get("type") or "private")
    user_id = _sender_user_id(callback)

    if not callback_id:
        return

    # SECURITY / ACCESS CONTROL:
    # Telegram CallbackQuery includes the user who pressed the button.
    # In private chats everyone is allowed. In CHANNEL_ID only ADMIN_USER_ID
    # is allowed. Unauthorized users get an Arabic popup and nothing is sent.
    if not is_authorized_action(chat_id, chat_type, user_id, is_button=True):
        answer_callback_query(
            callback_id,
            ARABIC_NOT_AUTHORIZED,
            show_alert=True,
        )
        return

    if not data.startswith("set:"):
        answer_callback_query(callback_id)
        return

    selection = data[4:]

    if selection != "all" and selection not in GROUPS:
        answer_callback_query(
            callback_id,
            "That question set is no longer available.",
            show_alert=True,
        )
        return

    if chat_id is None:
        answer_callback_query(
            callback_id,
            "I could not determine the target chat.",
            show_alert=True,
        )
        return

    if _job_is_active(chat_id):
        answer_callback_query(
            callback_id,
            "Questions are already being sent here. Use /stop_questions first.",
            show_alert=True,
        )
        return

    answer_callback_query(callback_id, "Starting quizzes…")

    if not start_job(chat_id, chat_type, selection):
        send_message(
            chat_id,
            "A quiz sequence is already active in this chat.",
        )

def handle_update(update: dict[str, Any]) -> None:
    if "message" in update:
        handle_message(update["message"])
    elif "channel_post" in update:
        handle_message(update["channel_post"])
    elif "callback_query" in update:
        handle_callback(update["callback_query"])


def set_commands() -> None:
    commands = [
        {
            "command": "send_questions",
            "description": "Choose chapters or previous exams",
        },
        {
            "command": "stop_questions",
            "description": "Stop the active quiz sequence",
        },
    ]
    telegram_call("setMyCommands", {"commands": commands})


def print_bank_summary() -> None:
    quiz_ready = sum(quiz_problem(q) is None for q in MCQ_BANK)
    print(f"MCQ bank records: {len(MCQ_BANK)}")
    print(f"Quiz-ready records: {quiz_ready}")
    print(f"Skipped/incomplete records: {len(MCQ_BANK) - quiz_ready}")
    print(f"TLS: {TRUSTSTORE_STATUS}")
    print(f"Protected shared chat: {CHANNEL_ID}")
    print(f"Authorized shared-chat user: {ADMIN_USER_ID}")
    print("Menu group counts:")

    for key in ALL_SEQUENCE:
        ready, skipped = questions_for_group(key)
        print(
            f"  {key:16s} -> {len(ready):3d} quiz-ready"
            + (f", {skipped} skipped" if skipped else "")
        )


def run_bot() -> None:
    if not BOT_TOKEN:
        print(
            "\nERROR: TELEGRAM_BOT_TOKEN is not set.\n\n"
            "PowerShell example:\n"
            '  $env:TELEGRAM_BOT_TOKEN="YOUR_NEW_BOT_TOKEN"\n'
            "  python send_mcq.py\n",
            file=sys.stderr,
        )
        raise SystemExit(2)

    print_bank_summary()

    telegram_call("deleteWebhook", {"drop_pending_updates": False})

    me = telegram_call("getMe")
    username = (me or {}).get("username", "unknown")
    print(f"Connected as @{username}")

    try:
        set_commands()
    except Exception as exc:
        print(f"Warning: could not set bot commands: {exc}", file=sys.stderr)

    print("Bot is running. Send /send_questions in Telegram.")
    print("Press Ctrl+C to stop the bot.\n")

    offset: int | None = None

    while True:
        try:
            payload: dict[str, Any] = {
                "timeout": LONG_POLL_TIMEOUT,
                "allowed_updates": ["message", "channel_post", "callback_query"],
            }
            if offset is not None:
                payload["offset"] = offset

            updates = telegram_call(
                "getUpdates",
                payload,
                request_timeout=LONG_POLL_TIMEOUT + 15,
            )

            for update in updates or []:
                try:
                    update_id = int(update["update_id"])
                    offset = update_id + 1
                    handle_update(update)
                except Exception as exc:
                    print(f"Update handler error: {exc}", file=sys.stderr)

        except KeyboardInterrupt:
            raise
        except Exception as exc:
            print(f"Long-poll error: {exc}", file=sys.stderr)
            time.sleep(3)


if __name__ == "__main__":
    try:
        run_bot()
    except KeyboardInterrupt:
        print("\nBot stopped.")
