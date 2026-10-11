"""Music recommendation engine (Phase 3 core): a standalone FastAPI service.

The bot feeds it listening-history events (play / skip / pick) and asks it
to rank autoplay candidates and pick exploratory seeds. See
docs/RECOMMENDER.md for the API contract and docs/PHASE3_PLAN.md for the
design this implements (P4 skip-weighted reputation, P5 explore/exploit,
P6 survivor ranking).
"""
