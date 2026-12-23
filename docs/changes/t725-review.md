# T-725 review of the generated Miro tools

- All 187 generated tools (read, restricted_read, write, high_risk; REST and SCIM) are registered behind x-mspbots-explicit-tools, each with `_meta.requiresExplicitGrant: true`. Only the deprecated `POST /v1/oauth/revoke` is left out.
- SCIM (/Users, /Groups) is served from https://miro.com/api/v1/scim.
- `miro_enterprise_create_board_export_task_export_link` returns a download link in plain text (SECRET_TOOLS); no other tool returns it.
- Withheld keys at every depth: urls and links, emails, phones, usernames, tokens and keys, custom fields, money, scripts and logs, counts and totals, photos.
- Lists are capped at 50 rows; a truncated reply says which cursor, offset or start_index to use next.
- Writes are sent once, without redirects. 429: not executed, retryable. 5xx, 408, 425, timeout, redirect, empty answer: may have been made, not retryable. Other 4xx: the vendor's reason.
- No `confirm` parameter. Old tools unchanged.
