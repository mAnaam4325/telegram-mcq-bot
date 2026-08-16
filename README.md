# Telegram MCQ Bot — Render deployment

Files:
- `app.py` — Flask webhook entry point
- `send_mcq.py` — bot logic, quiz sending, access rules
- `mcq_bank.py` — MCQ database
- `requirements.txt` — Python dependencies
- `render.yaml` — optional Render Blueprint configuration

## Access rules

Configured shared chat:
- `CHANNEL_ID = -1001177929764`
- `ADMIN_USER_ID = 5782121356`

Private chats:
- Any Telegram user may send `/send_questions` and use the quiz menu.

Configured channel:
- A channel post can display the menu.
- Only `ADMIN_USER_ID` can press a menu button to start sending quizzes in the channel.
- Other users receive the Arabic Telegram alert and no quiz job starts.

## Important

Do NOT commit your Telegram bot token to GitHub.
Set `TELEGRAM_BOT_TOKEN` as an environment variable in Render.

Because the token was previously exposed, revoke it in BotFather and use a newly generated token.
