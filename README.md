# ParFlow

ParFlow runs private Telegram golf days from registration and offline scoring through prop, team, and PvP settlement.

## Run locally

Python is managed by `uv`. The frontend’s built assets are included. Node and npm are needed when editing the frontend.

```sh
cp .env.example .env
uv sync --locked
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --no-access-log
```

Open [the local app](http://127.0.0.1:8000). The development bypass opens a local organizer profile with an empty Friends list. Create a flight, add guest slots, and start a round to try scoring. The previous group demo is available at `/?legacy=1`. The development bypass is rejected when `APP_ENV` is production or test.

Run `npm ci` and `npm run build` after editing the HTML or CSS. Run `uv run pytest` and `node --test tests/*.test.cjs` for automated checks.

## Set up a single flight

Apply the Alembic migrations before starting the app. **New flight** creates an organizer-owned roster with no preset players. Save other registered ParFlow users under **Friends** by Telegram user ID, exact verified phone match, or **Pick in Telegram**. People without a ParFlow profile can use a guest slot. In a real Telegram session, the host must configure the bot and its Main Mini App for these links.

Add up to six players. Choose a scorekeeper, then assign teams and one signed-in captain per team if playing teams. Start the round when the roster is ready. The profile average uses up to five completed rounds across all flights. The handicap index requires five locked rounds. Previous group rounds retain their existing match links.

## Configure the private Telegram pilot

The [pilot runbook](docs/private-telegram-pilot.md) covers setup and the single-flight receipt rehearsal. In **Settle & Check**, the single-flight organizer can copy `/settle flight_ID` and run it in the private group configured by `PILOT_CHAT_ID`. The bot locks synced scores and queues the scorecard and master settlement as PNG attachments. The same command can publish receipts for a flight already settled in the Mini App. Individual PvP wagers and press details stay in the Mini App.

1. Set `APP_ENV=production`, `DEV_AUTH_BYPASS=false`, `DATABASE_URL` (for example `mysql+asyncmy://...`), `PUBLIC_URL` (HTTPS), `BOT_TOKEN`, `BOT_USERNAME`, and a random `SESSION_SECRET` of at least 32 characters. Apply migrations before starting FastAPI.
2. Register the HTTPS URL as a Main Mini App in BotFather or configure a named Mini App and set `MINI_APP_SHORT_NAME`. Set `BOT_MODE=polling` or `BOT_MODE=webhook`. In webhook mode, set a separate `WEBHOOK_SECRET`. Run one bot-enabled process for the private pilot, with access logs disabled because bind URLs contain one-time credentials.
3. Add the bot as an administrator in the golf group and set `PILOT_CHAT_ID` to the group's numeric ID. Create a single flight in the Mini App. For the earlier group-match workflow, use `/register` or `/register YYYY-MM-DD Match title` to post a registration card and `/golf MATCH_ID` to open a specific match.
4. For standalone Telegram login, set `TELEGRAM_CLIENT_ID` and `TELEGRAM_CLIENT_SECRET` and register `PUBLIC_URL/api/v1/auth/telegram/callback` in BotFather. For email magic links, configure the SMTP settings for a STARTTLS relay. To grant access to a web-first organizer after their first email sign-in, run `uv run python -m app.manage grant-web-organizer CHAT_ID EMAIL "Display name"` after the group is registered.
5. Create a 15-minute bind link in the web dashboard, or create a guest link from the roster and share it directly with that guest. Redeem it with `/bind <token_or_url>` in a private chat with the bot. `/unbind` detaches the Telegram player link while preserving the underlying score history.

## Scoring and flight rules

- Automatic flights use a maximum of six players and distribute the available players evenly. With 11 players this yields 6 + 5. For smaller or unusual rosters, the organizer can assign groups of one to six. A flight can use the organizer as its scorekeeper when it has no signed-in member.
- Score edits are saved to local browser storage before they appear on screen. Keep the Mini App open during connectivity gaps. Device or Telegram settings can affect whether a cold offline launch restores the cached app. Reconnect to sync, and resolve any flagged edits before locking the round.
- **Settle round** requires 18 server-confirmed scores per player in every flight. It records one handicap history row per player. Use the editable group copy of the shared course template to set the actual course layout.
- The private pilot assumes Telegram group administrators can organize match days. An explicit web organizer grant also authorizes those actions.

## Bets and settlement

In a single flight with two assigned teams, the hole momentum strip shows Team A wins, Team B wins, pushes, and holes awaiting scores. Best-stroke badges appear on all tied leaders within a team once that team’s hole scores are complete. The scorecard uses local queued edits immediately and reconciles with the server when back online.

After settlement, open **Settle & Check** for payment cards, both PNG downloads, and the expandable **Double-Check Audit**. The audit shows every score, best-ball allocations, approved presses, and prop points under each viewer’s visible terms. The private table shows gross-to-net strokes and payments for a player’s own PvP wagers and presses.

For single flights, the seller can choose **Share prop** to open Telegram’s share dialog. An authenticated Telegram-linked spectator sees the shared prop and their own entry, including any amendment they can accept. Each prop has its own link. Spectators do not join the flight roster.

A team captain or PvP player can request a press at the next unstarted hole when the server has complete scores showing they are at least two holes down. Choose one hole or the remaining holes of the base wager. The additional stake starts at the base stake and the leading captain or opponent must approve any terms. Press requests expire after two minutes or earlier when **Start hole** or a score for the starting hole or a later hole closes the window. A score correction can make a pending press ineligible. Approved presses are settled separately and included in the corresponding team or PvP net. Overlapping presses on the same base wager are blocked.

- Assign flights before posting bets. Flight assignments freeze once an offer is posted. The pre-round prop window defaults to 15 minutes and can be closed earlier. Spectators can buy posted terms or submit a counter-offer for the seller to accept. The same rounded MMK payout applies either way, and accepted entry payouts count toward the exposure cap.
- For live props and amendments, sync the seller’s scores through the preceding hole. The server gives each window two minutes. Wait for it to expire or use **Start hole** online to close earlier. The first synced score for the starting hole or a later hole also closes the window. Score entry remains available offline.
- One amendment per original prop is available, with explicit acceptance per buyer. New scoring rules apply prospectively and the accepted odds apply to the whole entry. Once every accepted entry is out of reach, the seller can post one independent rescue on the remaining holes.
- Team best-ball segments are configured by the flight scorekeeper or organizer and lock when the segment starts. PvP requires both players’ consent. The wallet shows provisional scored-hole results and props whose outcomes are currently decided.
- Run `/settle` in Telegram, or choose **Settle round** in the scorecard. ParFlow locks the scores, records handicap history, and calculates exact minimum-transfer payment instructions. The receipts and the Hole 9 pulse post from a persisted delivery queue. Each PNG retries independently. Telegram does not provide an idempotency key for upload, so a process failure immediately after a successful send can cause a duplicate delivery.
- Group receipts list per-player category totals and payment instructions. Each PvP pair’s stake, terms, and breakdown stay in the participants’ views. Set `RECEIPT_FONT_PATH` to a suitable TrueType/OpenType font on the server if the default font does not cover your group’s names.
- The backend integration suite can also run against a dedicated MySQL test schema by setting `PARFLOW_TEST_DATABASE_URL`.
