# WhatsApp for the assistant

1. `cd ~/services/whatsapp && cp /path/to/this/folder/* .` then create `.env` (mode 600):
   `WHATSAPP_API_KEY=<random 32+ chars>` and `WEBHOOK_SECRET=<random 32+ chars>` (`openssl rand -hex 24`).
2. `docker compose up -d`, then start the session and show the QR in a browser on the server:
   `curl -s -X POST -H "X-Api-Key: $WHATSAPP_API_KEY" -H 'Content-Type: application/json' -d '{"name":"default"}' http://127.0.0.1:3010/api/sessions/start`
   then open `http://127.0.0.1:3010/api/screenshot?session=default` (QR). On the phone: WhatsApp > Linked devices > Link a device.
   Use a number you trust (your own, or a spare SIM): the assistant answers only the numbers in `owner_numbers`.
3. Add to `config.toml` (then `agent.py restart`):
   ```
   [whatsapp]
   enabled = true
   owner_numbers = ["<your number with country code, digits only>"]
   gateway_url = "http://127.0.0.1:3010"
   api_key = "<WHATSAPP_API_KEY>"
   webhook_secret = "<WEBHOOK_SECRET>"
   ```
4. Test: message yourself "where am I" or "send me the dentist invoice". `GET /v1/whatsapp/status` shows the link state.

The assistant never sends tokens, keys, passwords or pairing words over WhatsApp (it says so); it can send files (<= 64 MB)
and expiring share links (3 days, 5 downloads).
