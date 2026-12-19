# Same image for both containers: Freqtrade (pinned, tested version) + feedparser for RSS.
FROM freqtradeorg/freqtrade:2026.11
RUN pip install --user --no-cache-dir feedparser==6.0.11
COPY --chown=ftuser:ftuser intel /freqtrade/intel
