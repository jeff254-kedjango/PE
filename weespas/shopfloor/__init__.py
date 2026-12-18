"""The digital shop floor (Commerce M12 / WP-C12): shop-scoped presence, quick prompts, persistent conversations,
attachments with malware scanning, voice notes and voice-call signalling.

It lives in WEESPAS, apart from Commerce's financial persistence (plan 15 §10 item 7):

  identity      the Weespas session (services/auth_service.get_current_user) — never anything a client states
  permissions   Commerce WP-C8, asked per action through its shop-floor authority door (authority.py) — Weespas
                keeps no membership and decides nothing about one
  store         PostgreSQL tables ``sf_*`` under row-level security (models.py, security.py) for what persists;
                Redis for what must NOT persist (presence, the body of an unopened prompt, call signalling)
  media         attachments in a private directory, quarantined first, released only after a clean scan (scanner.py,
                attachments.py); call media never passes through or is stored by any server here (calls.py)

The HTTP contract: routers/shopfloor.py. The acceptance record: docs/commerce/wp-c12-acceptance-record.md.
"""
