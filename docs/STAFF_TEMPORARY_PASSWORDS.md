# POS staff temporary password workflow

- A POS owner or authorized user administrator creates each named account (or edits an
  existing account to set a temporary password). A temporary password is at least 12
  characters. The owner provides it privately to that employee.
- Sign in with the temporary password. The dedicated setup screen requires the current
  temporary password, a different personal password (at least 12 characters, three
  character categories), and confirmation. Saving opens the employee's existing workspace.
- All protected POS APIs, manager override credentials, and KDS stream tickets enforce
  pending-password/generation checks; temporary sessions have no effective POS access.
  Refreshing the session never bypasses the gate. The personal-password save issues a
  fresh session and revokes all prior credentials and outstanding approval grants.
- Existing accounts remain unchanged by migration. An owner can deliberately reset a
  staff account, invalidating its old access and refresh tokens. Forgotten temporary
  passwords use the same existing owner-admin reset form; no live credentials are exposed.
- A completely disconnected tablet cannot learn about a server-side reset. Local-only
  emergency drafts remain possible while the screen has already loaded; no payment,
  stock, or order posting works offline. On reconnect, rejected authentication locks
  the terminal and lets the employee preserve any unsent cart before sign-in.
  The draft stays bound to the same user ID. If payment or order status is uncertain,
  verify Orders before taking payment again. Drafts never auto-submit.
- The POS training launcher uses its own isolated fictional identity and is unchanged.
  Do not force-reset the training account or copy real passwords into training.
