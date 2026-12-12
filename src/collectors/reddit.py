"""Reddit collector using PRAW (official API).

Requires a free Reddit "script" app. If credentials are absent the collector
skips gracefully (status "skipped" in source_health) rather than failing.
Only posts mentioning a watchlist ticker/name/keyword are kept.
"""
from __future__ import annotations

from ..config import Source, Watchlist, env, load_watchlist
from .base import Collector, HttpClient, Item, SourceSkipped, TickerTagger


class RedditCollector(Collector):
    def __init__(self, source: Source, settings, http: HttpClient, tagger: TickerTagger,
                 watchlist: Watchlist | None = None):
        super().__init__(source, settings, http, tagger)
        self._watchlist = watchlist or load_watchlist()

    def collect(self) -> list[Item]:
        client_id = env("REDDIT_CLIENT_ID")
        client_secret = env("REDDIT_CLIENT_SECRET")
        user_agent = env("REDDIT_USER_AGENT") or self.settings.http.user_agent
        if not client_id or not client_secret:
            raise SourceSkipped("REDDIT_CLIENT_ID/SECRET not set in .env")

        import praw  # lazy import

        reddit = praw.Reddit(
            client_id=client_id,
            client_secret=client_secret,
            user_agent=user_agent,
            check_for_async=False,
        )
        reddit.read_only = True

        items: list[Item] = []
        for subreddit in self.source.subreddits:
            for post in reddit.subreddit(subreddit).new(limit=self.source.limit):
                title = post.title
                body = post.selftext or ""
                # Keep only posts that mention something on the watchlist.
                if not self.tagger.tags(title, body):
                    continue
                items.append(
                    Item(
                        source_id=self.source.id,
                        external_id=post.id,
                        url=f"https://www.reddit.com{post.permalink}",
                        author=str(post.author) if post.author else None,
                        title=title,
                        body=body,
                        published_at=str(post.created_utc),
                    )
                )
        return items
