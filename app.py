"""
Webhook entry point for Render.

Render hosts this Flask app. Telegram sends updates to the webhook endpoint,
and send_mcq.py handles commands, menus, access control, and quiz sending.
"""

from __future__ import annotations

import os
import threading
from flask import Flask, abort, jsonify, request

import send_mcq


app = Flask(__name__)

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

if not WEBHOOK_SECRET:
    raise RuntimeError("WEBHOOK_SECRET is not set.")

if not send_mcq.BOT_TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN is not set.")

WEBHOOK_PATH = f"/telegram/{WEBHOOK_SECRET}"


@app.get("/")
def health():
    return jsonify(
        {
            "ok": True,
            "service": "telegram-mcq-bot",
            "mode": "webhook",
        }
    )


@app.post(WEBHOOK_PATH)
def telegram_webhook():
    # Telegram can include this header when secret_token is configured in setWebhook.
    received_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if received_secret != WEBHOOK_SECRET:
        abort(403)

    update = request.get_json(silent=True)
    if not isinstance(update, dict):
        return jsonify({"ok": True})

    # Return HTTP 200 to Telegram quickly. The existing bot logic may make
    # outbound Telegram API calls and start a quiz-sending background job.
    threading.Thread(
        target=send_mcq.handle_update,
        args=(update,),
        daemon=True,
        name=f"telegram-update-{update.get('update_id', 'unknown')}",
    ).start()

    return jsonify({"ok": True})


def configure_telegram() -> None:
    if not RENDER_EXTERNAL_URL:
        # This is useful for local imports/tests. On Render this variable exists.
        print("RENDER_EXTERNAL_URL is not set; webhook was not configured.")
        return

    webhook_url = f"{RENDER_EXTERNAL_URL}{WEBHOOK_PATH}"

    result = send_mcq.telegram_call(
        "setWebhook",
        {
            "url": webhook_url,
            "secret_token": WEBHOOK_SECRET,
            "allowed_updates": ["message", "channel_post", "callback_query"],
            "drop_pending_updates": False,
        },
    )

    try:
        send_mcq.set_commands()
    except Exception as exc:
        print(f"Warning: could not set bot commands: {exc}")

    me = send_mcq.telegram_call("getMe")
    username = (me or {}).get("username", "unknown")

    print(f"Connected as @{username}")
    print(f"Webhook configured: {bool(result)}")
    print(f"Webhook URL: {webhook_url}")
    print(f"Protected shared chat: {send_mcq.CHANNEL_ID}")
    print(f"Authorized shared-chat user: {send_mcq.ADMIN_USER_ID}")


configure_telegram()
