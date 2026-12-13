# ParFlow private Telegram pilot

## What to have ready

- A BotFather bot username, with its token entered directly into the deployment environment. A fresh pilot bot keeps the rehearsal independent of any existing bot. Use the Main Mini App for the pilot and leave `MINI_APP_SHORT_NAME` blank. Telegram adds the match identifier to the launch link. [Telegram Mini App setup](https://core.telegram.org/bots/webapps#launching-the-main-mini-app)
- A private Telegram group and a group admin who can add the bot as an administrator. Telegram’s membership lookup for other users is guaranteed when the bot is an administrator. [Telegram group membership lookup](https://core.telegram.org/bots/api#getchatmember)
- An always-on host for one Python process, a public HTTPS origin with a valid certificate, and a dedicated MySQL rehearsal database. Use a rehearsal database even if testing inside the intended golf group. Real rounds should use their own database so rehearsal scores never contribute to handicap history.
- For settlement receipts, use one organizer and three other test players. Have the organizer and another player accept a PvP wager so you can check pair privacy from a teammate’s account. The legacy group rehearsal below uses 11 golfer profiles and two spectators.
- If testing standalone browser sign-in, also configure the Telegram Login client in BotFather and a STARTTLS SMTP relay. Keep the client secret and SMTP password with the other deployment secrets. The core Telegram rehearsal can run with these settings empty. [Telegram Login setup](https://core.telegram.org/bots/telegram-login#registering-your-allowed-urls)

## Set up the rehearsal

1. Copy `.env.pilot.example` to `.env` in the rehearsal checkout. Put the bot token, MySQL credentials, and random session secret in the host’s environment or a restricted `.env` file. Use a real HTTPS origin for `PUBLIC_URL`. Use polling for this rehearsal.
2. Add the bot to the group and make it an administrator. If the numeric group ID is unknown, leave the application stopped, send `/pilot_id@YOUR_BOT_USERNAME` in the group, and run `uv run python -m app.pilot discover` on the host. Set `PILOT_CHAT_ID` to the returned negative ID. The helper reads the addressed update and prints the group ID.
3. In BotFather, configure the bot’s Main Mini App URL to the exact `PUBLIC_URL`. For browser Telegram login, register `PUBLIC_URL/api/v1/auth/telegram/callback` as an allowed redirect URI. For email login, configure the relay in `SMTP_*`.
4. Install, migrate, and check the release. From the checkout, run:

   ```sh
   uv sync --locked --no-dev
   uv run --locked --no-dev alembic upgrade head
   uv run --locked --no-dev python -m app.pilot check
   ```

5. Run the app with one worker behind the host’s HTTPS ingress. Disable request logging at the proxy as well if it records full bind URLs. For a reverse proxy on the same machine, the app command is:

   ```sh
   uv run --locked --no-dev uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
   ```

   Use the bind address required by the hosting provider if ingress runs separately. From the deployed host, run:

   ```sh
   uv run --locked --no-dev python -m app.pilot check --remote
   ```

   This checks the HTTPS app and disabled demo endpoint, then verifies the bot’s identity, private group, admin status, and webhook or polling configuration. It uses read-only calls.

## Rehearse single-flight receipts

1. Open the Main Mini App from the organizer’s Telegram account and create a flight titled **ParFlow rehearsal · dummy scores**. Add three test players, assign teams and captains, and start the round. Use nominal MMK amounts for calculation only.
2. Accept a PvP wager between two players. Use dummy scores to get one side two down and approve a press before its start hole. Complete all 18 holes for everyone and wait for the scorekeeper to see **Synced**.
3. The organizer copies the command from **Settle & Check** and sends `/settle flight_ID` in the configured private group. When using multiple bots in that group, address the command as `/settle@YOUR_BOT_USERNAME flight_ID`. The bot settles the flight and queues both receipts. If the flight was already settled in the Mini App, the command queues its existing results.
4. Open `parflow-scorecard.png` and `parflow-settlement.png` in Telegram. Compare the scorecard and net payment instructions against **Settle & Check**. The group receipt shows category totals and who pays whom. The two PvP participants can see their individual wager and press details in **Double-Check Audit**. A teammate outside the pair can check that those details are absent from their view.
5. Repeat the same command after both files arrive. The bot should report that both receipts have already been posted. A group admin who did not organize the flight should be unable to publish it.

## Rehearse the legacy group workflow

Use a match title such as **ParFlow rehearsal · dummy scores** and use nominal MMK amounts for calculation only. Test the seeded Mandalay template before using the actual course.

1. **Registration and roles.** The organizer runs `/register YYYY-MM-DD ParFlow rehearsal`. Test all RSVP buttons and check that one post updates in place. Add a guest in the lobby. From the guest’s Telegram account, redeem a guest bind link in the bot’s private chat before creating a separate playing profile. Have a normal member attempt to lock and confirm they are denied. Lock the roster as organizer, then check `/golf` opens the correct match on both phones.
2. **Flights.** Auto-balance to 6 + 5 and designate both scorekeepers. For the calculation below, use manual assignments to put golfer labels A1, A2, B1, B2, S and X in Flight 1, and R1–R5 in Flight 2. Verify A1, A2, S appear in that order among Team A’s slots. Finalize this before posting any bet.
3. **Opening bets.** S sells Par ≥ 17 at 1×. Spectator 1 opens the **Buy Action** group card and buys 1,001 MMK. Spectator 2 counters with Par > 17 at 1.25× and the same stake. S accepts and the payout displays as 1,251 MMK. Flight 1 sets Team A to A1/A2/S and Team B to B1/B2 for holes 1–9 with 100 MMK per losing player. Flight 2 sets R1/R2 versus R3/R4/R5 for hole 1 at 100 MMK. S and B1 agree to a 100 MMK-per-hole PvP offer with Give 2 to S.
4. **Offline and cutoff.** On Flight 1, use **Start hole** online, then confirm the original market is closed on a spectator’s phone. With the scorecard still open, take one phone offline, enter a score, and confirm the queue badge. Have a second signed-in device edit that same score before reconnecting, then resolve the conflict and continue with the score sheet below. Try entering the other flight’s scores as an ordinary player and confirm the UI or API blocks the edit.
5. **Amendment.** Sync S’s scores for holes 1 and 2. Propose Birdie = 2 and 1.5× from hole 3. Spectator 1 accepts and sees a 1,502 MMK payout. Spectator 2 declines and keeps the 1,251 MMK amount. Close the window with **Start hole** or let it expire before playing hole 3.
6. **Turn and rescue.** Complete holes 1–9 for both flights and check the group receives one turn update. Through hole 12, S records bogey on every hole. With no pars and six holes left, neither original entry can reach its threshold. S posts Par ≥ 4 over holes 13–18 at 2×. Spectator 1 buys 1,000 MMK in the new window. Confirm the original entries are still present. Wait for closure before hole 13.
7. **Settlement.** Enter the remaining scores and wait for both phones to show **Synced**. The organizer runs `/settle` in the group and repeats it once. Check that the two PNGs arrive, the group wallet matches the figures below, both PvP participants see their pair terms, and an unrelated spectator sees only the public PvP subtotals. Verify that repeating settlement leaves the totals and handicap history unchanged.
8. **Optional browser paths.** Sign in through Telegram Login and the email magic link separately. Verify that an email link works once. Try linking and unlinking a disposable account in the private bot chat after settlement so the original scoring identity stays easy to verify during the round.

### Score sheet and expected results

Everyone records par on all holes except S, who records bogey on holes 1–12, and A1, B2 and R1, who each record one birdie. A1 and R1 birdie hole 1 and B2 birdies hole 2. The template’s Give 2 holes are 4 and 15. S finishes gross 84. The three players with birdies finish 71 and everyone else finishes 72.

Amounts are in MMK. Positive totals are receivables and negative totals are payables.

| Player | Prop net | Team net | PvP net | Total |
|---|---:|---:|---:|---:|
| S | −753 | −34 | −1,000 | −1,787 |
| A1 | 0 | −33 | 0 | −33 |
| A2 | 0 | −33 | 0 | −33 |
| B1 | 0 | +50 | +1,000 | +1,050 |
| B2 | 0 | +50 | 0 | +50 |
| X | 0 | 0 | 0 | 0 |
| R1 and R2, each | 0 | +150 | 0 | +150 |
| R3, R4 and R5, each | 0 | −100 | 0 | −100 |
| Spectator 1 | −498 | 0 | 0 | −498 |
| Spectator 2 | +1,251 | 0 | 0 | +1,251 |
| **Total** | **0** | **0** | **0** | **0** |

Pass the rehearsal when the scorecard matches the gross scores, the final wallet matches the table, the minimum is 10 transfers with outgoing and incoming payments each totaling 2,651 MMK, and the devices confirm offline recovery and access boundaries. Save any discrepancies with the match ID, client platform, action and timestamp. Keep the rehearsal database separate when starting the first real match.
