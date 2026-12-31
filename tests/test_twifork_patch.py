from __future__ import annotations

from types import SimpleNamespace

import bs4

from twikit.x_client_transaction.transaction import ClientTransaction

from tg_to_x.clients.twifork_patch import (
    _IMPORTMAP_INDICES_CACHE,
    apply_twifork_importmap_patch,
    extract_importmap,
)


class _FakeTxSession:
    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.requested_urls: list[str] = []

    async def request(self, *, method: str, url: str, headers=None, **kwargs):
        self.requested_urls.append(url)
        text = self.responses.get(url, "<!doctype html>404")
        return SimpleNamespace(text=text, content=text.encode("utf-8"), status_code=200 if url in self.responses else 404)


async def test_twifork_importmap_patch_resolves_remapped_chunks():
    apply_twifork_importmap_patch()
    _IMPORTMAP_INDICES_CACHE.clear()

    html = """
    <html>
      <head>
        <script type="importmap">
        {
          "imports": {
            "https://abs.twimg.com/x-web/x-web/assets/startup-dynamic-old.js": "https://abs.twimg.com/x-web/x-web/assets/startup-dynamic-real.js",
            "https://abs.twimg.com/x-web/x-web/assets/signer-old.js": "https://abs.twimg.com/x-web/x-web/assets/signer-real.js"
          }
        }
        </script>
      </head>
      <body>
        <script>const entryHref = "https://abs.twimg.com/x-web/x-web/entry-client-test.js";</script>
      </body>
    </html>
    """
    soup = bs4.BeautifulSoup(html, "lxml")
    assert extract_importmap(soup) == {
        "https://abs.twimg.com/x-web/x-web/assets/startup-dynamic-old.js": "https://abs.twimg.com/x-web/x-web/assets/startup-dynamic-real.js",
        "https://abs.twimg.com/x-web/x-web/assets/signer-old.js": "https://abs.twimg.com/x-web/x-web/assets/signer-real.js",
    }

    session = _FakeTxSession(
        {
            "https://abs.twimg.com/x-web/x-web/entry-client-test.js": 'import{a}from"./assets/startup-dynamic-old.js";',
            "https://abs.twimg.com/x-web/x-web/assets/startup-dynamic-real.js": (
                'function ec(){return import(`./signer-old.js`).then(e=>e.default())}'
                'headers.set(`x-client-transaction-id`,r);'
            ),
            "https://abs.twimg.com/x-web/x-web/assets/signer-real.js": "const a=parseInt(b[30],16),c=parseInt(b[36],16),d=parseInt(b[45],16),e=parseInt(b[14],16);",
        }
    )

    tx = ClientTransaction()
    row_index, key_bytes_indices = await tx.get_indices(soup, session, {})
    assert row_index == 30
    assert key_bytes_indices == [36, 45, 14]
    assert "https://abs.twimg.com/x-web/x-web/assets/startup-dynamic-real.js" in session.requested_urls
    assert "https://abs.twimg.com/x-web/x-web/assets/signer-real.js" in session.requested_urls
