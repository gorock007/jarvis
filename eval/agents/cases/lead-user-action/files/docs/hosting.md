# The hosted copy

Runs on Harbor, project `tally`. A push to `main` deploys it.

## Secrets

Harbor → project `tally` → Settings → Secrets. A new secret needs a redeploy (the button on the same page).

- `MAIL_FROM`: the sender address. Set.
- `CRON_SECRET`: any long random text. Harbor's scheduler sends it with each nightly call, so nobody else can trigger
  the mail. Make one with `openssl rand -hex 32` and paste it in. Not set yet.
