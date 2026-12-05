"""Real Brave smoke of the built extension in disposable browser contexts."""

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count
from typing import Any
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout, ClientWebSocketResponse
from browser_fixture import ImageTransfer, stage

DEBUG_ORIGIN = "http://127.0.0.1:9222"
DEADLINE_SECONDS = 55


@dataclass
class Browser:
    socket: ClientWebSocketResponse
    serial: count

    async def call(
        self, method: str, params: dict[str, Any], session: str | None = None
    ) -> dict[str, Any]:
        request_id = next(self.serial)
        message = {"id": request_id, "method": method, "params": params}
        if session is not None:
            message["sessionId"] = session
        await self.socket.send_json(message)
        async with asyncio.timeout(5):
            while True:
                response = await self.socket.receive_json()
                if response.get("id") != request_id:
                    continue
                if "error" in response:
                    raise RuntimeError(f"{method} failed: {response['error']['code']}")
                return response["result"]

    async def evaluate(
        self, expression: str, session: str, *, user_gesture: bool = False
    ) -> Any:
        response = await self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
                "userGesture": user_gesture,
            },
            session,
        )
        if "exceptionDetails" in response:
            raise RuntimeError("browser evaluation failed")
        return response["result"].get("value")

    async def until(self, expression: str, session: str) -> Any:
        async with asyncio.timeout(9):
            while True:
                result = await self.evaluate(expression, session)
                if result:
                    return result
                await asyncio.sleep(0.15)

    async def inspect(
        self, url: str, subject: str | None, transfers: list[ImageTransfer]
    ) -> dict[str, Any]:
        context = await self.call(
            "Target.createBrowserContext", {"disposeOnDetach": True}
        )
        context_id = context["browserContextId"]
        try:
            target = await self.call(
                "Target.createTarget",
                {
                    "url": "about:blank",
                    "browserContextId": context_id,
                    "background": True,
                },
            )
            attachment = await self.call(
                "Target.attachToTarget",
                {"targetId": target["targetId"], "flatten": True},
            )
            session = attachment["sessionId"]
            navigation = await self.call("Page.navigate", {"url": url}, session)
            if "errorText" in navigation:
                raise RuntimeError("fixture navigation failed")
            try:
                await self.until(
                    "document.querySelector('body > button')?.textContent", session
                )
            except TimeoutError as error:
                details = await self.evaluate(
                    "({origin: location.origin, title: document.title, "
                    "fixtureError: document.documentElement.dataset.fixtureError, "
                    "resources: performance.getEntriesByType('resource').map("
                    "resource => [new URL(resource.name).pathname, resource.responseStatus])})",
                    session,
                )
                raise RuntimeError(
                    f"staging sidebar did not register: {details}"
                ) from error
            await self.evaluate(
                "document.querySelector('body > button').click()", session
            )
            if subject is None:
                await self.until(
                    "document.querySelector('[role=status] a')?.getAttribute('href') === "
                    "'/api/output-gallery/session'",
                    session,
                )
                return {"showsSignIn": True}
            await self.until(
                "document.querySelector('main img')?.naturalHeight === 320", session
            )
            initial = await self.evaluate(
                "document.querySelectorAll('main li').length", session
            )
            if subject == "alice":
                await self.until(
                    "Array.from(document.querySelectorAll('main button')).find("
                    "button => button.textContent.trim() === 'Load older outputs') !== undefined",
                    session,
                )
                await self.evaluate(
                    "Array.from(document.querySelectorAll('main button')).find("
                    "button => button.textContent.trim() === 'Load older outputs').click()",
                    session,
                )
                await self.until(
                    "document.querySelectorAll('main li').length === 17", session
                )

            result = await self.evaluate(
                """({
                    names: Array.from(document.querySelectorAll('main li span'),
                                      node => node.textContent),
                    firstImageWidth: document.querySelector('main img').naturalWidth,
                    padding: getComputedStyle(document.querySelector('main section')).paddingTop
                })""",
                session,
            )
            if result["padding"] != "12px":
                raise RuntimeError("compiled Tailwind styles did not load")
            if any(not name.startswith(subject + "-") for name in result["names"]):
                raise RuntimeError("another subject's file appeared in the browser")
            if len(result["names"]) != (17 if subject == "alice" else 1):
                raise RuntimeError("browser showed an incorrect owner-scoped total")
            if initial != (16 if subject == "alice" else 1):
                raise RuntimeError("browser showed an incorrect first page")
            for index in range(initial):
                image = f"document.querySelectorAll('main img')[{index}]"
                await self.evaluate(
                    image + ".scrollIntoView({block: 'center'})", session
                )
                await self.until(image + ".naturalHeight === 320", session)

            preview_bytes = [
                event.size
                for event in transfers
                if event.profile == subject and event.kind == "thumbnail"
            ]
            if len(preview_bytes) < initial or max(preview_bytes) > 128 * 1024:
                raise RuntimeError("first page did not load bounded thumbnails")
            if any(
                event.profile == subject and event.kind == "content"
                for event in transfers
            ):
                raise RuntimeError("browser loaded originals before opening an image")
            await self.evaluate(
                "document.querySelector('main li a').click()",
                session,
                user_gesture=True,
            )
            async with asyncio.timeout(8):
                while True:
                    original_bytes = [
                        event.size
                        for event in transfers
                        if event.profile == subject and event.kind == "content"
                    ]
                    if original_bytes:
                        break
                    await asyncio.sleep(0.15)
            if len(original_bytes) != 1 or original_bytes[0] <= sum(preview_bytes):
                raise RuntimeError(
                    "opening the image did not load exactly one full-size original"
                )
            await self.evaluate(
                "document.querySelector('body > button').click()", session
            )
            await self.until("document.querySelector('main section') === null", session)
            await self.evaluate(
                "document.querySelector('body > button').click()", session
            )
            await self.until(
                f"document.querySelectorAll('main li').length === {initial} && "
                "document.querySelector('main img')?.naturalHeight === 320",
                session,
            )
            return {
                "firstPage": initial,
                "totalVisible": len(result["names"]),
                "decodedThumbnailWidth": result["firstImageWidth"],
                "thumbnailBytesBeforeOpen": sum(preview_bytes),
                "originalTransfersBeforeOpen": 0,
                "oneOpenedOriginalBytes": original_bytes[0],
                "reopened": True,
                "panelPadding": result["padding"],
            }
        finally:
            await self.call(
                "Target.disposeBrowserContext", {"browserContextId": context_id}
            )


async def main() -> None:
    async with (
        asyncio.timeout(DEADLINE_SECONDS),
        stage() as frontend,
        ClientSession(timeout=ClientTimeout(total=6)) as client,
    ):
        async with client.get(DEBUG_ORIGIN + "/json/version") as response:
            data = await response.json()
        websocket = data["webSocketDebuggerUrl"]
        if urlsplit(websocket).hostname != "127.0.0.1":
            raise RuntimeError("expected loopback DevTools")
        async with client.ws_connect(websocket) as socket:
            browser = Browser(socket, count(1))
            alice = await browser.inspect(
                str(frontend.server.make_url("/fixture/session/alice")),
                "alice",
                frontend.transfers,
            )
            bob = await browser.inspect(
                str(frontend.server.make_url("/fixture/session/bob")),
                "bob",
                frontend.transfers,
            )
            anonymous = await browser.inspect(
                str(frontend.server.make_url("/")), None, frontend.transfers
            )
    print(
        json.dumps(
            {
                "observedAt": datetime.now(UTC).isoformat(),
                "browser": data["Browser"],
                "fixture": "compiled Comfy sidebar extension with synthetic host and Keycloak tokens",
                "alice": alice,
                "bob": bob,
                "anonymous": anonymous,
                "disposedBrowserContexts": 3,
            }
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
