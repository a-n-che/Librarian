"""Time budgets shared by LLM calls and the streaming search transport."""

from threading import TIMEOUT_MAX

RETRIEVAL_SECONDS = 2
REPLAY_SECONDS = 120
# The replay sweeper can wait for the call, retrieval and replay in one native
# Condition.wait(). Leave one whole second for rounding a float deadline.
MAX_LLM_TIMEOUT = int(TIMEOUT_MAX) - RETRIEVAL_SECONDS - REPLAY_SECONDS - 1
