"""Aggregate views of private rows (core/rls.py VIEWS) — what the public surfaces count, without the rows.

``saved_listings``, ``shop_subscriptions``, ``comment_likes`` and ``listing_inquiries`` are private to the user (and,
for subscriptions and inquiries, the shop's owner): under row-level security the runtime role reads only the
principal's own rows. The counts the feed, a comment thread, a shop profile and the ranking card show — and the next
sequence number of a seller's inquiry inbox, which the ASKER's request assigns — come from these owner-owned views,
which expose the aggregate and nothing else. Lightweight table constructs: not part of ``Base.metadata`` (the views
are created by core/rls.py on PostgreSQL and by core/database.py on SQLite).
"""
from sqlalchemy import column, table

listing_save_counts = table("listing_save_counts", column("listing_id"), column("saves"))
shop_follower_counts = table("shop_follower_counts", column("shop_id"), column("followers"))
comment_like_counts = table("comment_like_counts", column("comment_id"), column("likes"))
listing_inquiry_inbox_seq = table("listing_inquiry_inbox_seq", column("seller_id"), column("max_seq"))
