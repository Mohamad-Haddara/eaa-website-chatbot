"""Scrapy runs on Twisted. Here Twisted's asyncio reactor is put on the event loop that is
already running, so Scrapy and the asyncio code (the Azure SDKs) share one loop, and a
spider callback or item pipeline can await an Azure call directly.

    asyncio.run(main())          # the loop, driven by asyncio as usual
      ensure_reactor()           # Twisted joins that loop (once per process)
      await crawl ... (Scrapy)   # any number of crawls, one after another
    stop_reactor_threads()       # at the very end, so the process can exit
"""

from __future__ import annotations

import asyncio


def ensure_reactor() -> None:
    """Install Twisted's asyncio reactor on the running event loop and start it, once per process.

    Call it from inside a running event loop, before anything imports twisted.internet.reactor.
    Raises RuntimeError if Twisted is already tied to another event loop or reactor.
    """
    from scrapy.utils.reactor import install_reactor

    loop = asyncio.get_running_loop()
    install_reactor()  # does nothing when it is already installed
    from twisted.internet import reactor

    if getattr(reactor, "_asyncioEventloop", None) is not loop:
        raise RuntimeError("Twisted's reactor is tied to another event loop (or isn't the asyncio reactor)")
    if not reactor.running:
        # reactor.run() would try to run the loop itself; this does only its start-up part
        # (it starts the thread pool Scrapy uses for DNS lookups) while asyncio keeps the loop going.
        reactor.startRunning(installSignalHandlers=False)


def stop_reactor_threads() -> None:
    """Stop the reactor's thread pool, whose threads would otherwise keep the process alive.

    Safe to call when the reactor was never installed. Call it once, when all crawls are done.
    """
    import sys

    if "twisted.internet.reactor" not in sys.modules:
        return
    from twisted.internet import reactor

    pool = getattr(reactor, "threadpool", None)
    if pool is not None:
        pool.stop()
        reactor.threadpool = None