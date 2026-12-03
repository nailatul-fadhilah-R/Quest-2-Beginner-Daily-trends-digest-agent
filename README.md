# Daily Tech Trends Digest Agent

Reads 5 tech RSS feeds and writes a daily 5-bullet digest with source links and post ideas for a brand.

## Setup
Python 3.9+, no external dependencies.

    export ANTHROPIC_API_KEY=your_key   # optional, enables LLM mode
    python digest_agent.py --brand "Your Brand"

## Options
- `--brand`     brand name used for post ideas
- `--hours`     article freshness window (default 24)
- `--offline`   skip the LLM and use the rule-based digest
- `--feed N=U`  override default feeds (repeatable)
- `DIGEST_MODEL` env var changes the model (default claude-sonnet-5-5)

Output is printed and saved to `digests/digest-YYYY-MM-DD.md`.

## Daily schedule (cron, 08:00)
    0 8 * * * cd /path/to/digest_agent && ANTHROPIC_API_KEY=your_key python3 digest_agent.py --brand "Your Brand"
