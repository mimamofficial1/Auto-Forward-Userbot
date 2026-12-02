# MRN_Prime-Forward-Bot

A Powerful And Efficient Telegram Bot Designed To Forward Videos And Documents From Multiple Source Channels To Multiple Target Channels Without The "Forwarded From" Tag.

**Join Telegram - [MRN_Officialx](https://t.me/MRN_Officialx)**

## What's New ? 
- Now User Can Set There Source And Target Chat From Bot PM.

## Features

- **Multi-Source & Multi-Target**: Supports Forwarding From Multiple Source Channels To Multiple Destination Channels.
- **Content Filtering**: Per-Channel Toggles For Text, Documents, Videos, Photos, Audio, Voice, Video Notes, GIFs And Stickers.
- **Duplicate Protection**: Same File (Matched By Telegram's `file_unique_id`) Coming From Two Sources Is Posted Only Once To A Target. Toggle: Settings → Content Types → Skip Duplicates.
- **Captions & Footer**: Custom Caption Templates, Footer (Also On Text Messages), Replace / Remove Words, Whitelist / Blacklist.
- **Tag Removal**: Forwards Messages Without The "Forwarded From" Tag.
- **Instant Delivery**: Optimized Queue Processing For Near-Instant Forwarding.
- **Flood Wait Handling**: Automatically Handles Telegram's Flood Wait Limits.
- **Keep-Alive**: Built-In Web Server To Keep The Bot Running On Platform Like Heroku/Koyeb.

## Configuration

The Bot Is Configured Using .

| Variable | Description | Required | Default |
| :--- | :--- | :--- | :--- |
| `API_ID` | Your Telegram API ID From [my.telegram.org](https://my.telegram.org) | Yes | - |
| `API_HASH` | Your Telegram API Hash From [my.telegram.org](https://my.telegram.org) | Yes | - |
| `BOT_TOKEN` | Your Bot Token From [@BotFather](https://t.me/BotFather) | Yes | - |
| `WEB_SERVER` | Set To `True` To Enable The Keep-Alive Web Server. | Optional | `True` |
| `PORT` | Port For The Web Server. | Optional | `8080` |
| `TG_WORKERS` | Number Of Pyrogram workers. | Optional | `4` |
| `APP_URL` | URL Of Your Deployed App (Used For Self-Pinning To Keep Awake). | Yes | `None` |
| `MONGO_URI` | MongoDB Connection String. | Yes | - |
| `DB_NAME` | MongoDB Database Name. | Optional | `SilentXBotz` |
| `OWNER_ID` | Telegram User ID Of The Bot Owner (Admin Commands). | Recommended | `None` |
| `LOG_CHANNEL` | Channel ID Where Bot Events Are Logged. | Optional | `None` |
| `FSUB_CHANNELS` | Force-Subscribe Channels (`id:link,id:link`). | Optional | - |


## Deployment

### Deploy on Heroku

[![Deploy](https://www.herokucdn.com/deploy/button.svg)](https://heroku.com/deploy)

1. Click The Button Above.
2. Fill In The Required Environment Variables.
3. Click **Deploy app**.
4. Turn On The **worker** Dyno (And **web** Dyno If Using `WEB_SERVER`).

### Deploy on Koyeb/Render (Using Docker)

1. Fork This Repository.
2. Create A New Service On Koyeb/Render.
3. Select "Docker" As The Deployment Method.
4. Set The Environment Variables.
5. Deploy.

### Local Deployment

1. **Clone the repository:**
   ```bash
   git clone https://github.com/NBBotz/Auto-Forward-Bot.git
   cd Mrn_OfficialXForward
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Set environment variables:**
   You can create a `.env` file or export them in your terminal.
   ```bash
   export API_ID=your_api_id
   export API_HASH=your_api_hash
   export BOT_TOKEN=your_bot_token
   export MONGO_URI=your_mongodb_uri
   export OWNER_ID=your_telegram_id
   ```

4. **Run the bot:**
   ```bash
   python bot.py
   ```

## Credits

- Built With [Pyrogram](https://github.com/pyrogram/pyrogram)
- Maintained By [MRN_Officialx](https://t.me/MRN_Officialx)
