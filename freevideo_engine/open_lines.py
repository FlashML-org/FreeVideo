"""The lines (WebSockets) open pages hold, closed when a service is told to end.

aiohttp waits for every request in progress before it ends, and a page's line is one for as long as the page is open: the
launcher waited its whole time for that and then ended the service by force, with its own closing work undone.
"""
import asyncio
import weakref

from aiohttp import web, WSCloseCode

CLOSE_SECONDS = .8      # for the pages to answer that their line is closed
# run_app's shutdown_timeout, for any other request in progress, such as a video a page has not read to its end. aiohttp waits
# this long twice, before and after it cuts the request off. All of it stays under the three seconds the launcher gives when
# its window is closed.
REQUEST_SECONDS = .8


def close_when_ending(app):
    """Close every line of this app, whichever route opened it, once the app shuts down."""
    lines = weakref.WeakSet()

    async def opened(request, response):
        if isinstance(response, web.WebSocketResponse):
            lines.add(response)

    async def close(app):
        closing = [asyncio.ensure_future(line.close(code=WSCloseCode.GOING_AWAY)) for line in list(lines) if not line.closed]
        if closing:
            _, late = await asyncio.wait(closing, timeout=CLOSE_SECONDS)
            for each in late:
                each.cancel()
            await asyncio.gather(*closing, return_exceptions=True)
    app.on_response_prepare.append(opened)
    app.on_shutdown.append(close)
