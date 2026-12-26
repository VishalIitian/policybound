# Put the demo on AWS

One small EC2 server runs two containers: the app, and Caddy in front of it for HTTPS.

```
visitor --HTTPS--> Caddy (443) --> policybound (8000, not reachable from outside) --> FastRouter
                                         |
                                         v
                                   SQLite on a volume
```

`serve --public` is what makes it safe to share. It caps model spend per day ($0.50 by default, about 500
conversations at the measured $0.001), limits messages per visitor, refuses to start without a staff key, turns off
the baseline mode, and puts the demo data back when a new chat starts after 30 quiet minutes. That reset also deletes
earlier chats, approvals and the audit log.

## 1. AWS account

1. Sign in, turn on MFA for the root user, and check **Billing → Credits** for what is left and when it expires.
2. In **Billing → Budgets**, create a monthly budget with an email alert (say $5). It warns; it doesn't stop anything.

## 2. The server

In EC2, choose the Mumbai region (ap-south-1) and launch an instance:

- **Image:** Ubuntu Server LTS. **Type:** a small one the console marks "Free tier eligible", with 1 GB of memory or
  more. **Disk:** 16 GB.
- **Key pair:** create one and keep the `.pem` file private.
- **Security group:** SSH (22) from *My IP* only; HTTP (80) and HTTPS (443) from anywhere. Nothing else: port 8000
  stays closed.

Then allocate an **Elastic IP** and associate it, so the address survives a stop and start. Public IPv4 addresses cost
money once credits or free hours run out, so release it when you delete the server.

## 3. Install Docker

```bash
ssh -i key.pem ubuntu@SERVER_IP
sudo apt update && sudo apt install -y docker.io docker-compose-v2
```

## 4. Copy the code

From your own machine. This sends the committed files only, so no key or database goes along, and the server needs no
GitHub login:

```bash
git archive --prefix=policybound/ HEAD | ssh -i key.pem ubuntu@SERVER_IP 'tar x'
```

## 5. Settings

On the server:

```bash
cd policybound/deploy
cp .env.example .env && chmod 600 .env
openssl rand -hex 24        # use this as POLICYBOUND_ADMIN_KEY
nano .env
```

With no domain, `SITE_ADDRESS` can be the IP with dashes under sslip.io, a free service that points such names at the
IP: `203-0-113-7.sslip.io`. With a domain, point an A record at the Elastic IP and use that name.

## 6. Start

```bash
sudo docker compose up -d --build
sudo docker compose ps          # app should become "healthy"
sudo docker compose logs -f
```

Open `https://SITE_ADDRESS`. The first certificate can take a minute.

## 7. Check before sharing the link

- `http://` redirects to `https://`.
- A demo customer's chat works, and `/admin` shows nothing without the key.
- `http://SERVER_IP:8000` doesn't answer.
- More than 8 messages in a minute gets "please wait".

## Later

| To | Do |
| --- | --- |
| Update | repeat step 4, then `sudo docker compose up -d --build` |
| Stop | `sudo docker compose down` |
| Start with an empty store | `sudo docker compose down`, then `sudo docker volume rm policybound_app_data` (this also resets the day's spend) |
| Stop paying | terminate the instance **and** release the Elastic IP |

## Limits

- One process and one SQLite file. That suits a demo, not a busy shop.
- A restart ends open chats and clears the per-visitor counts. The day's spend is kept.
- The per-visitor limit counts addresses, so someone with many addresses gets past it. The daily cap still holds.
