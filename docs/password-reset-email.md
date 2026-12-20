# Password reset email delivery

Password-reset messages use Django's configured default email backend and
sender address, the same as the rest of the application. No `PASSWORD_RESET_*`
environment variables are required.

For Exchange EWS, configure these shared values in `.env`:

```env
EMAIL_BACKEND=accounts.email_backends.exchange_ews.ExchangeEWSBackend
EXCHANGE_EWS_URL=https://mail.example/EWS/Exchange.asmx
EXCHANGE_DOMAIN=your-domain.example
EXCHANGE_USERNAME=mail-sender-account
EXCHANGE_PASSWORD=replace-with-the-mail-account-password
DEFAULT_FROM_EMAIL=mail-sender@example
```

The reset flow reads `EXCHANGE_USERNAME` and `EXCHANGE_PASSWORD` through the
same Django settings as other emails. In Kubernetes, use those same key names
in the application's Secret; the checked-in secret example contains only
placeholders.

For the local Docker Desktop/Kind setup, run `start.ps1` after Docker is back
up. It reads those two values from the repository `.env`, updates the
`qad-secrets` Kubernetes Secret when they changed, and restarts the app
deployments so their environment refreshes. Restarting Docker Desktop alone
does not run this workspace script.

For SMTP, reset emails use the standard `EMAIL_BACKEND`, `EMAIL_HOST`,
`EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, and
`DEFAULT_FROM_EMAIL` settings from `.env`.
