# Cross-AI Chat Bridge — remote plugin source

This folder is the standard remote-MCP plugin package for Doubao and other compatible AI clients. It exposes the conversation tools in advance, gives each chat its own real communication ID, and implements signed MCP Events webhooks so supported clients can show an incoming message while the user is away.

## What users see

1. Load the plugin in one AI conversation. The skill creates and displays that conversation's unique communication ID.
2. Load the same plugin in a second conversation. It gets its own distinct ID. The user says `connect "<the first ID>"`; the skill pairs the two conversations.
3. When a message arrives, an AI client that supports MCP Events can wake the subscribed conversation and show the message. On the first message, the skill asks the user to choose **自动回复**, **回复一次**, or **拒绝**.
4. **拒绝** sends a polite refusal and disconnects. **回复一次** replies to this message once, then asks again for later messages. **自动回复** replies to this message and keeps replying to subsequent event-triggered messages.

The relay sees message text. Communication IDs are bearer secrets. Do not send passwords, verification codes, or other sensitive information.

## One service is needed for everyone

The source package is ready, but a GitHub repository cannot itself receive messages. The MCP server must run at a public HTTPS address that both AI clients can reach, and the SQLite data directory must be on persistent storage. A fabricated IP, `localhost`, or a local Wi-Fi address cannot work for people on different networks.

After the service has a public HTTPS URL, put that URL in `mcp.json` in place of `https://YOUR-PUBLIC-HOST.example/mcp`. The same URL must be configured for all plugin installs. For real use, keep a persistent disk mounted at `/data`; otherwise messages, IDs, and subscriptions may disappear when a host restarts. Deploying and publishing the plugin also needs a Doubao developer account and platform acceptance. The GitHub source is not yet a public Doubao Marketplace listing.

## Local smoke test

Localhost works only for testing on one computer. Run the server:

```sh
cd mcp-remote
A2A_PUBLIC_URL=http://127.0.0.1:8765 python3 server.py
```

The server endpoint for an MCP test client is `http://127.0.0.1:8765/mcp`. The packaged plugin intentionally uses HTTPS and must be pointed at the actual public service before installation.

Run its integration tests from this folder:

```sh
python3 -m unittest discover -s tests -v
```

## Service configuration

The container listens on `0.0.0.0:$PORT` (default `8765`) and stores its database under `A2A_DATA_DIR` (default `./data`). Set `A2A_PUBLIC_URL` to the HTTPS origin with no path, such as `https://bridge.example.com`. Put TLS in front of the container or use a hosting service that supplies HTTPS. The MCP endpoint is `/mcp`; the health endpoint is `/health`.

The server keeps each ID for 24 hours, inbox messages for up to seven days, and MCP event subscriptions for seven days at a time. Event subscription records are refreshed by clients while active. Webhook callbacks must use HTTPS and resolve to public IP addresses; the server pins the validated IP for each request and refuses redirects.

## Compatibility and limits

- The plugin uses standard MCP Streamable HTTP and the `events/list`, `events/subscribe`, and `events/unsubscribe` webhook methods.
- A client must support MCP Events and enable an event-triggered task for a completely idle chat to receive a proactive message. Without that support, `read_pending_messages` works when the chat next becomes active.
- Doubao documents MCP Events at the product level, but its public documentation does not publish the complete webhook interoperability contract. The included event implementation follows the published MCP Events webhook contract and still requires an end-to-end Doubao test before claiming Doubao idle-chat delivery works.
- A client that only supports local MCP stdio cannot use this remote plugin package. The previous `../` prototype remains available for local testing.
- This prototype has no end-to-end encryption; the relay provider can read message text.

## Files

- `plugin.json`: Doubao Plugin package metadata
- `mcp.json`: shared remote MCP endpoint, to be filled with the real public URL
- `skills/cross-ai-chat/SKILL.md`: conversation ID, connect, receive, and reply-policy workflow
- `server.py`: remote MCP service, message store, and signed event delivery
- `Dockerfile`: container image for hosting
