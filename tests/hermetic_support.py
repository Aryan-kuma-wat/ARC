"""Shared support for tests that swap in a hermetic AppResolver (M6.9).

Since M6.9, Phase 1 checks a resolved application path against the *executor's*
trusted roots as well as the resolver's. A test that gives the engine a resolver
rooted in a temp directory must therefore also give it an executor that trusts the
same roots; otherwise the launch is (correctly) rejected before dispatch.

This helper does not weaken anything in production: it only builds a normal
``Executor`` with explicit roots, exactly as a caller injecting ``executor=`` would.
"""

from executor import Executor


def use_executor_trusting(engine, resolver) -> Executor:
    """Give ``engine`` and its planner one Executor trusting ``resolver``'s roots.

    Reads the resolver's private ``_trusted_roots``; that is acceptable in a test
    helper and keeps the two root sets identical by construction.
    """
    executor = Executor(trusted_roots=resolver._trusted_roots)
    engine.executor = executor
    engine.planner.executor = executor
    return executor
