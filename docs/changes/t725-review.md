# T-725 review of the generated Miro tools

- Registered (behind x-mspbots-explicit-tools): 45 plain reads. SERVED stays ("read",); write, delete, high_risk and restricted_read are kept in the table, not registered.
- Added 20 operations missing from the table (experimental API, AI interaction logs, app metrics). SCIM (/Users, /Groups) uses another host and the deprecated /v1/oauth/revoke are not included.
- Withheld keys at every depth: urls and links, emails, phones, usernames, tokens and keys, custom fields, money, scripts and logs, counts.
- Lists are capped at 50 rows; a truncated reply says which cursor or offset to use next.
- Generated writes are sent once, without redirects. 429: not executed, retryable. 5xx, timeout, redirect, empty answer: may have been made, not retryable. Other 4xx: the vendor's reason.
- confirm=true removed from the generated tools. Old tools unchanged.
- To open writes later: add "write"/"high_risk" to SERVED in tools/generated.py once the gateway is ready.
