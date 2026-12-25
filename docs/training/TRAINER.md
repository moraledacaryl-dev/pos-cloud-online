# POS Training — trainer guide

This is a separate practice application building the POS screens reviewed at source revision `615f1161c654a43856f3def3a4ff5e0bd8db7ccc`. It uses the actual POS screens and business rules with fictional records. It does not contact Accounting, Inventory, Operations, Beds24 or payment services. Normal integration health is a labelled training fixture; it is not a live connectivity result. Kitchen refreshes use a participant-bound local stream.

## Set up the computer

Use the package for the computer: Mac Apple Silicon, Mac Intel, or Windows 64-bit. Extract the complete package before opening it. No separate Python, Node or database installation is needed. The launcher opens the employee course; closing the launcher stops its local services and keeps the practice files.

These packages follow the existing unsigned training distribution. Mac builds use an ad-hoc signature and are not Apple notarized; Windows has no trusted publisher signature. Confirm the source and checksums before opening. Follow the computer's normal security process or ask its administrator; do not disable device protections. Physical first-open prompts still need checking on the employee's computer.

## Assign the duty

The employee creates a practice name, passcode and duty profile. Use **Cashier**, **Kitchen & bar**, or **Shift supervisor**. A training duty changes only the fictional practice permissions; it does not grant live access.

There are 45 lessons across ten sections. The employee sees only the assigned duty's lessons. Practical lessons have guided practice, another attempt with help available, and an independent task. Short knowledge checks are completed once. New attempts use fresh fictional records and references. Lessons include knowledge checks as well as practical POS tasks; they are identified separately in the course results.

The steps do not grant a pass. Practical tasks are checked against saved source POS records: item, quantity, table, guest, payment, references, refund, drawer or station status as applicable. An independent attempt completed after requesting steps is recorded as **Completed with help**, and needs a fresh independent pass. Earlier attempts stay in history.

## Review the work

Open **Trainer folder** in the desktop launcher. The private `trainer-key` file contains the local trainer access key. Open **Trainer review** from the course and enter that key. Keep it with the trainer.

Review the attempts, notes, help requests and saved POS records. Free-text trainer notes are retained without keyword scoring. Give a specific review note and return the employee for more practice when needed. Course sign-off is enabled only after all assigned practical tasks, knowledge checks and final shift exercises pass.

Observe an actual practice shift before signing off. Check that the employee identifies the correct order, handles payment evidence correctly, counts physical cash accurately, responds safely to an interruption and gives a clear handover. Device setup, real card-terminal results, printers, cash drawers and production integration delivery require separate supervised checks; a practice result does not establish that those devices work.

If a passcode is forgotten, use the trainer view's passcode reset for that profile. Earlier work is retained and previous sign-ins are invalidated. Give the replacement passcode only to the employee.

## Keep the saved work

Data is local to this operating-system user and computer:

- Mac: `~/Library/Application Support/HiddenOasis/pos-training`
- Windows: `%LOCALAPPDATA%\HiddenOasis\pos-training`

Do not delete this folder when updating the program. Keep a copy through the organization's normal private computer backup procedure. The employee and class progress downloads are review reports, not restorable copies of the complete practice database. An update does not automatically merge different computers' classes.

Every attempt has its own business database. Source receipts and offline-draft caches are separated by attempt, and active form entries and notes are saved for continuation. A passed attempt is preserved. The final shift uses a fresh, linked scenario rather than separate disconnected transactions.

## If practice will not open

Close an earlier POS Training window before opening another. Other training applications can remain open. The launcher uses loopback ports 3430 and 8430. In **Trainer folder**, check `logs/` and any `launcher-error.log`; keep existing data while investigating. Never point the program at a live database, supply live integration credentials or copy a live `.env` file into its installation.

## Verification files

`RELEASE.json` identifies the compiled source, course version, production baseline and platform. `SHA256SUMS.txt` verifies the package file. `TRAINING-VERIFICATION.json` records native startup, employee browser checks, fresh login after restart and preservation of the learner, attempt, notes, workspace and private keys. Screenshots and source test results are retained in the GitHub build artifacts.

Owner-review source update: 615f1161 has verified booking selection, independent verify/post-settlement access, safe Recall and daily dashboard indicators. The dashboard video and new role previews remain unapproved; no manifest enables them. Do not assign or publish until owner review.

## Breakfast owner preview (not published to employees)

The actual Room Breakfast workflow was activated on POS source
`2ff4a6bbb46f034589da78b447b3ac2b20617fdc` (protected run 51677014561).
The base employee course stays version 2026.12.24.3 with 45 existing lesson
IDs; all histories, approved media and assessments remain in place.
Only an explicitly launched local owner preview
(`POS_TRAINING_BREAKFAST_PREVIEW=1`) exposes the two reserved breakfast
practice IDs. No live keys, connection, real guest data, or external calls
are used. Trainer unlock is required per eligible named practice learner.
If an approved, hash-verified video exists, the video acknowledgment and
questions must pass first, then the trainer opens that exact video revision. A revised approved clip or older owner-test unlock requires a fresh video check and trainer permission; earlier practice history is preserved. The preview
may be reviewed without an approved video only in the explicit owner test
mode, using a separate no-media owner-test permission. A declared but unusable approved clip cannot use that bypass; do not distribute that mode or publish any pending video to staff.
Each practice opens a new fictional, independent booking/entitlement and
real local POS order/KDS record. The owner may review cashier and kitchen
practice before deciding on media approval and release. Reception allowance
practice belongs to Accounting training; no fake Accounting production
connection is used in the POS training app.

The hosted training gate runs both the original course/browser checks and
the separate breakfast owner-preview cashier desktop and kitchen tablet
checks. A normal course never exposes the preview lessons or breakfast
practice navigation.

## Extra videos (reference only)

The review candidate adds an independent local video library namespace, not course lessons.
The exact owner-approved role/file/SHA catalogue requires
`approved-media/companion-manifest.json` with a single `staff` or `manager`
group and matching approved entries. Copy only the applicable, already verified
clip bytes to the same directory, preserving the existing graded manifest and learner history.
Never place a supervisor package on a general staff device. Never merge the two groups.
These clips appear only in Video library as Extra video · no grades; a reference cannot
acknowledge or unlock a graded lesson, assessment or breakfast preview. The original
course, version, independent practice, approval and previous results stay unchanged.
