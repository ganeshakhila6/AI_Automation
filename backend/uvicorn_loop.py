import asyncio


def playwright_loop_factory() -> asyncio.AbstractEventLoop:
    proactor_loop = getattr(asyncio, "ProactorEventLoop", None)
    if proactor_loop is not None:
        return proactor_loop()
    return asyncio.new_event_loop()


def supports_playwright_subprocesses(
    loop: asyncio.AbstractEventLoop | None = None,
) -> bool:
    proactor_loop = getattr(asyncio, "ProactorEventLoop", None)
    if proactor_loop is None:
        return True
    return isinstance(loop or asyncio.get_running_loop(), proactor_loop)
