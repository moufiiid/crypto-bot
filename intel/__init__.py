"""Intel service: fundamentals whitelist + keyword news scoring for the Freqtrade bot.

Runs as its own Docker container next to Freqtrade. It never trades; it only writes
small JSON files into user_data/intel/ that the strategy and the pairlist read.
"""
