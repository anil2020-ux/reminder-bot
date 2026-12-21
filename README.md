# Group Task Reminder Bot

One Python process manages one-time and recurring tasks for multiple groups.
Each group can connect one Discord server and channel, one Telegram chat,
and an email list built from its members.

## Install and run

Use Python 3.11+ from the repository root.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
python -m unittest -v
# Configure .env as described below before starting
python -m bot
```

Run one instance per database. Keep the process running and persist the SQLite
file across deployments. SQLAlchemy creates tables on startup. See schema.sql
for the equivalent initial SQLite schema. For PostgreSQL, create an empty
database and use DATABASE_URL=postgresql+psycopg://user:password@host/dbname
instead. TIMEZONE sets the initial IANA zone for new groups. Keep .env, logs
(recipient IDs and addresses), and the database private.

Configure at least one chat bot to manage tasks. Leave unused tokens empty.
SMTP alone can deliver existing tasks. Restart after changing credentials.

- **Discord** — Create an application and bot in the Developer Portal, enable
  Server Members Intent and set DISCORD_TOKEN. The client requests guilds
  and members. Install with bot and applications.commands scopes, View Channel
  and Send Messages. Global slash commands may take time to appear. Run
  /settings in the desired channel first. Users with Manage Server administer
  tasks. To switch channels, run /settings with options discord=CHANNEL_ID
  in the new channel (enable Developer Mode to copy IDs).
- **Telegram** — Create a bot with @BotFather and set TELEGRAM_TOKEN. Use
  polling without another poller or webhook. Add it to the group with send
  rights. Promote it to admin for chat_member updates and reliable admin
  checks. Admin status or disabling privacy via /setprivacy lets it observe
  ordinary messages. Telegram cannot enumerate all members. Ask existing
  members to send /join. Tap the welcome message's Start bot button and
  press Start in private to opt into DMs across groups. A private /start
  also works. The link doesn't grant group membership. Blocked DMs are
  disabled until /start is sent again.
- **Email** — Set SMTP_HOST, SMTP_FROM, SMTP_PORT (587 for STARTTLS or 465
  with SMTP_SSL=true), SMTP_USER and SMTP_PASSWORD as required by your
  provider. Use an authorized sender. **Every address is visible to every
  recipient** in To. Obtain consent before adding addresses. Each notification
  includes a responsive HTML layout and a plain-text version.

### Turn on email from Telegram

After configuring SMTP and restarting the bot, open the private menu and
select your group. In **Members → Add or update member**, enter the member’s
actual ID and address, for example `id=2 email=sam@example.com`. Repeat for
each consenting recipient. In **Settings → Enabled channels**, enter
`telegram,email` or `telegram,email,discord` for a linked Discord group.
Check any task with custom channels as well. It must include email or use
the group defaults.

The group mailing list receives assignments, scheduled reminders, hourly
overdue notices, requests for verification, hourly review reminders,
requests for changes, completion thanks and skipped turns. Linked Discord
channels receive the same updates when enabled. For repeating tasks, the
completion or skip notice includes the next person and due date. The new
assignment can arrive as a separate message. Email replies do not change
tasks. Use the Telegram buttons to report and verify work.

[Desktop email preview](docs/email-preview.png) · [Mobile email preview](docs/email-mobile.png)

## Bottom shortcut on mobile and desktop

Tap the previous **Task menu** button once after updating to load the new
keyboard. New groups get it automatically. In private, open the bot from
**Private menu** and press **Start**. No slash command is needed.

- **Group** — Task menu, My tasks, Report done, Skip turn, Upcoming, Overdue,
  Rotations, Join and Private menu. Group taps and results are visible to everyone.
- **Private** — Task menu, My tasks, Report done, Skip turn, All tasks,
  Switch group and Cancel. Admins also get Create, Edit, Delete, Reviews,
  Members and Settings. Select the group first if you belong to several.
- **New tasks** — saving a task announces it once to each enabled Telegram
  group, linked Discord channel and group email list. The announcement
  includes the assignee, local date and time, repeat schedule and next person.
  It covers any reminder already due. Later rotations keep their usual wording.
- **Assignments** — members who have started the bot get an actionable DM
  when assigned a new turn. If a reminder is already due, it doubles as the
  assignment message. Other members can use the group keyboard immediately.
  Group task details, reminders and follow-ups have Report done and Skip
  turn buttons. Reporting submits the turn for review. Skipping requires
  confirmation. A button for an old turn cannot change a later turn.

If the keyboard is hidden, tap the keyboard icon beside the message box.
Telegram sends button labels as normal chat messages. Make the bot an
admin or disable privacy mode so the group shortcuts reach it. Use the
existing commands as a fallback, including /menu to restore the keyboard
if another bot replaces it. Shortcuts leave unfinished forms. You still
type custom values such as titles, names, and dates.

## Shared Telegram menu

Send /menu in the group or tap **Group tasks** in a new welcome message.
Anyone can browse **All tasks**, **Upcoming**, **Overdue**, and **Rotations**.
Tap **View details** or a numbered task button for its description and turn order. The board uses the group's
timezone and shows the current assignee, next person, status and recurrence.
Overdue includes unfinished Telegram turns, including repeats.

Navigation changes the shared message for everyone. Pin the message for easy
access and tap **Refresh** on a list to fetch the latest changes. Use **Open private menu** to open the bot privately and press Start if prompted.
Task actions enforce the same permissions as commands.

## Private Telegram menu

Already running on Windows? Stop the bot with Ctrl+C in PowerShell. From
the repository folder run these commands. Keep your current .env and database.

```powershell
git pull --ff-only origin main
.\.venv\Scripts\python.exe -m bot
```

1. Make the bot a group admin so it can verify membership. Tap **Start bot**
   in the welcome message and press Start. Alternatively, send /join in
   the group once, then /start in the bot's private chat. Use /menu there
   to return. If you belong to several groups, tap the one you want.
2. As a group admin, choose **Create Task**. Type the name and tap people
   in rotation order. Tap again to remove a person. Choose **Continue**,
   a repeat schedule, the first date, the local time and reminder timing.
   You can type a date like 2030-08-10 and a time like 8:00 PM.
3. Check the group, timezone and rotation before tapping **Save**.
   The conversation stays private. Scheduled reminders still go to the
   configured destinations. Use **Members** to check who can be assigned.
   Anyone missing can send /join in the group.
4. **Edit Task** changes one field at a time. **Delete Task** requires
   confirmation. **Settings** lets admins change the timezone, reminders
   and channels. Regular members can use **View Tasks** and **My Tasks**.
   Existing group commands still work.

The private home screen shows your open task count and the earliest open task.
Button taps update the current screen. Only buttons in the latest menu are active. Send /cancel or /menu to
discard an unfinished task. Restarting clears unfinished menus. Saved
tasks remain in the database.

## Admin setup

Discord examples use the options field of /settings (ephemeral).
On Telegram send settings privately to the bot with the group ID from
the welcome message, e.g. `/settings -1001234567890 members`. Group
/settings without options shows current settings to admins.

1. To link chats, issue `code` in the group whose settings and tasks you
   want to keep. An admin on the other platform enters `link CODE` within
   ten minutes. Only share the code privately with a trusted admin. Redeem
   in a standalone chat with no tasks and only automatically observed
   accounts. Linking enables the new platform and imports those accounts.
   Both platforms' admins can now manage the shared group.
2. Use `members` to find internal member IDs. Talking to the Telegram bot
   or invoking a Discord command registers that account. Match accounts
   manually. To transfer a Discord ID from member 4 to member 1, first
   use `member id=4 discord=-`, then
   `member id=1 discord=123456789012345678 email=alice@example.com`.
   Reassign tasks from the old record if needed. Create a new member with
   `member name="Sam Lee" telegram=123456 email=sam@example.com`.
   Use a dash to clear an optional identity or email. Only add verified IDs.
   Without a platform ID the reminder shows the name and cannot mention
   or DM the person on that platform.
3. Set `timezone=Europe/London offsets=1d,1h,0 enabled=discord,telegram,email`.
   Use a subset to disable channels or `enabled=none` to pause notifications.
   New groups default to their first chat and at-due reminders. Changing
   timezone preserves existing due instants. The new zone applies to display,
   future calendar calculations and date input.

## Task commands

| Telegram | Discord | Input |
| --- | --- | --- |
| /addtask | /task add | fields |
| /edittask | /task edit | task ID then fields |
| /deletetask | /task delete | task ID |
| /tasks | /task list | all, upcoming, mine, or internal member ID |
| /mytasks | /task list | use mine on Discord |
| /done | /task done | task ID |
| /skip | /task skip | task ID |

Admins create, edit and delete. Everyone can list. Admins and assignees can skip pending turns.
Telegram tasks require an assignee report and admin verification for completion. Member filters match the current turn.
Use the slash command's separate task_id and fields options on Discord.
Telegram examples (replace dates and IDs as needed):

```
/addtask title="Wash dishes" assigned=1,2,3 due=2030-08-10T18:00 recurrence=weekly offsets=1d,1h,0 description="Include pans"
/edittask 1 assigned=2 due=2030-08-11T10:00 channels=telegram,email
/edittask 1 description="" offsets=default channels=default recurrence=3d
/tasks upcoming
/done 1
```

Title, assigned and due are required for creation. Quote values containing
spaces. Use a single ID for fixed assignment or a comma-separated rotation
in turn order. Editing assigned starts at the first listed person. Status
accepts pending or skipped. For tasks without Telegram delivery, done is also available. Closing a repeat immediately advances it
to the next pending occurrence. Reopen a one-off with status=pending and
a new future due date. A channels override selects from enabled group channels.
Offsets are lead times (up to ten) with 0 for due time. Intervals use m, h,
d or w from one minute through 366 days.

Recurrence defaults to none. Daily, weekly and monthly use local calendar
time, with short months clamped to their last day. Custom intervals use
elapsed time. Enter a future local date through 2100. Nonexistent local input
times are rejected and ambiguous times use the first occurrence.

## Group encouragement and verification

For tasks with Telegram enabled, the current turn stays pending after the due
time. The group gets a friendly mention one hour after the deadline and every
hour after that, including overnight, until the turn is reported or skipped. This also applies
to existing overdue tasks when you upgrade. The configured reminder offsets
still control ordinary reminders. Follow-ups and appreciation go to enabled group
destinations without additional private messages.

### Report and verify

1. Only the current assignee can report completion. Send `/done 2` in the
   group for task #2, or privately choose **Report done → task → Send for
   verification**. The assignee needs a linked Telegram account.
2. The task stays with that person as **Awaiting verification**. Reminders
   to the assignee stop. A group request asks admins to check the work
   immediately and every hour from the report time.
3. An admin taps **Approve** or **Send back** in the group, or opens
   **Reviews** in the private menu. An admin who did the task must get
   another admin’s approval unless Telegram confirms they are the only
   human admin. Old review buttons cannot approve a newer submission.
4. Approval thanks the assignee and closes the turn. Sending it back keeps
   the same assignee and resumes pending reminders. Report again when ready.
   To skip a pending task, the assignee or an admin can send `/skip 2`.
   Skips send encouragement without a verification step.

On approval or skip, the next person takes the first future date on the
original schedule. Missed dates never consume extra turns. On startup,
SQLAlchemy adds the task_reviews table to existing databases. Pending
reviews survive restarts.

## Delivery and recovery

APScheduler checks SQLite or PostgreSQL every five seconds. Edits affect the
next scan. A restart picks up pending tasks and queued retries. For a pending
occurrence with several elapsed offsets only the latest is queued. If multiple hourly
check-ins were missed, only the latest is sent to enabled group destinations.
Repeats without Telegram delivery still advance automatically when due.
One-offs remain actionable. Already queued messages have a snapshot of the reminder.

Each occurrence, offset and destination type has a unique delivery record,
including separate DMs. Failures retry independently after 5, 10 and 20
seconds (plus polling latency). Closed DMs are terminal. Partial SMTP failures
retry only refused envelope recipients. Inspect reminders_sent.state and the
service logs for failures. Confirmed deliveries aren't replayed. A crash or
timeout between provider acceptance and database confirmation can still cause
duplicates because these services do not offer transactional delivery.

Tests run offline with simulated provider calls. To verify real credentials,
use a private test group with consenting recipients, link accounts, enable
all three channels, start Telegram DMs, and create a one-off task due in
two minutes with offsets=0. Check both chat mentions, both DMs and one
email with the full To list.

## Restart an existing Android installation

Open Termux:Boot once. In Termux, from the folder containing your existing
`.env` and `.venv`, run `python phone.py install`. This installs
`~/.termux/boot/start-bot.sh` and starts the bot in the current session.
An existing different script is left alone. Check it before installing a
second launcher. Keep the laptop copy stopped.

Use `python phone.py status` in another Termux session to check the process.
Verify connectivity separately with **Task menu** in Telegram.
Use `python phone.py` to start again after a manual stop. Ctrl+C in the
foreground stops this run. The launcher retries unexpected exits after 30
seconds. Android can still terminate Termux itself. Allow background battery
use for Termux and Termux:Boot and test after rebooting and unlocking.
