# 🧱 lego-master

A Python (`discord.py`) Discord bot designed for **Railway** deployment with:
- **PostgreSQL** support on Railway (`DATABASE_URL`) and automatic **SQLite** fallback for local development
- **One-time CID Verification** (users DM their CID directly to the bot or use `!link` / `/link`)
- **IGN Updates** (interactive **Update IGN** button/modal right after verification, plus `!ign` / `/ign`)
- **Multi-code Reward System** (issue single or multiple codes per event/reason, push immediately via DM, or let users run `!claim` / `/claim`)
- **Human-Solved Gift Code Redeemer** (Ragnarok M: Eternal Love SEA official portal `https://party.xd.com/event/2021feba`; displays the official CAPTCHA image for manual entry — no OCR or automated bypass; default server: **Eternal Love**)
- **Admin Controls** via both **Discord commands** (`!` prefix + `/` slash) and a **password-protected Web Admin Dashboard** (including one-click **Revert Link**, bulk CSV uploads, and an interactive **Code Redeemer** queue with per-Player-ID status cards)

---

## Quick Start (Local Development)

1. Install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and fill in your values:
   ```bash
   cp .env.example .env
   ```
   Required:
   - `DISCORD_TOKEN` — your bot token from the [Discord Developer Portal](https://discord.com/developers/applications)
   - `ADMIN_PASSWORD` — password for the web admin dashboard (defaults to username `admin`)
3. Enable **Message Content Intent** and **Server Members Intent** in the Discord Developer Portal → your app → **Bot** → *Privileged Gateway Intents*.
4. Run the bot:
   ```bash
   python main.py
   ```
   - Local SQLite DB is automatically created at `data/lego_master.db`.
   - Web admin dashboard is available at `http://localhost:8080`.

---

## Deploy to Railway

1. Push this repository to GitHub.
2. In [Railway](https://railway.app), click **New Project → Deploy from GitHub repo** and select `reorder1/lego-master`.
3. Add a **PostgreSQL** database plugin in the same Railway project (`DATABASE_URL` is injected automatically).
4. In your bot service's **Variables** tab, configure:
   - `DISCORD_TOKEN` *(required)*
   - `ADMIN_PASSWORD` *(required to unlock the web dashboard)*
   - `ADMIN_USERNAME` *(optional, default `admin`)*
   - `ADMIN_USER_IDS` *(optional, comma-separated Discord User IDs allowed to run admin commands in DMs/servers)*
   - `GUILD_ID` *(optional, for instant slash-command sync and verified role assignment)*
   - `VERIFIED_ROLE_ID` *(optional, role automatically granted upon CID verification)*
5. Railway uses `railway.toml` (`startCommand = "python main.py"`, healthcheck on `/health`) automatically.
6. Generate a public domain on your Railway service to access the Web Admin Dashboard.

---

## Discord Commands

### For Users
| Action | Prefix Command | Slash Command | Notes |
| --- | --- | --- | --- |
| Claim & verify CID | DM your 10-digit CID directly, or `!link <CID>` | `/link <cid>` | One-time match; asks to confirm or rename exact IGN |
| Update IGN | `!ign <new_ign>` | `/ign <new_ign>` | Works anytime after verification |
| Unlink own CID | `!unlink [CID]` | `/unlink [cid]` | Allowed **only** for the Discord account that previously linked it |
| Set game server | `!server [name or id]` | `/server <server>` | Default: **Eternal Love** (`90001`). Also supports **Memory of Faith** (`90002003`) and **Midnight Party** (`90002`) |
| View profile | `!profile` | `/profile` | Shows CID, IGN, server, and pending reward count |
| Claim rewards | `!claim` *(DMs only)* | `/claim` | Use `/claim` in server channels; delivers pending codes privately with a **Redeem Code(s)** button |
| Redeem gift code(s) | `!redeem <codes...>` | `/redeem <codes> [server]` | Displays the official `party.xd.com` CAPTCHA image for manual entry and logs redemption results |

### For Admins
| Action | Prefix Command | Slash Command |
| --- | --- | --- |
| Add/update user | `!adduser <CID> <IGN>` | `/admin_add_user` |
| Bulk upload users | `!uploadusers` *(attach CSV)* | `/admin_upload_users` |
| Revert CID link | `!revert <CID>` | `/admin_revert` |
| Add reward code(s) | `!addreward <CID> "<event>" <code1,code2>` | `/admin_add_reward` |
| Bulk upload rewards | `!uploadrewards` *(attach CSV)* | `/admin_upload_rewards` |
| Push pending rewards | `!sendrewards [CID]` | `/admin_send_rewards` |
| View stats | `!stats` | `/admin_stats` |

### Web Dashboard Assisted Redeemer
Open the **⚔️ Code Redeemer** tab in the password-protected dashboard to:
- Load verified or all 10-digit CIDs from the database and paste gift codes.
- Select the target server (**Eternal Love** `90001` selected by default).
- Step through each `(CID, code)` pair by manually reading the official `party.xd.com` CAPTCHA image and pressing **Enter**.
- Track live per-Player-ID status cards (`✓` succeeded, `≡` already claimed, `✗` failed, `⏳` active, `•` queued), copy failed items for manual fallback, and review persisted redemption history.

### CSV Formats
- **Users CSV** (10-digit numeric CID required):
  ```csv
  CID,IGN
  1234567890,BrickBuilder
  0987654321,MasterCreator
  ```
- **Rewards CSV** (multiple rows for the same event or `;`-separated codes are supported):
  ```csv
  CID,Event,Code
  1234567890,Winter Contest,CODE-AAAA-1111;CODE-BBBB-2222
  0987654321,Winter Contest,CODE-CCCC-3333
  ```

---

## Running Tests

```bash
pytest -v
```
