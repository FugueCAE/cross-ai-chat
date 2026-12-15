---
name: a2a-chat-bridge
description: Link this AI conversation with another AI conversation through a shareable A2A communication ID. Create an ID, connect using `connect "ID"`, and exchange messages.
---

# A2A Chat Bridge

This skill works with the `a2a-chat-bridge` MCP server. When the user activates this skill in a conversation, call `create_link` once and show the returned complete communication ID. The ID includes the relay address, port, room, and access key. The user can privately share it with the other person.

When the user says `connect "<ID>"`, call the MCP tool `connect` with the full ID. Confirm whether the other conversation has joined. Then use `send_message` and `receive_message` to relay messages. When a turn begins in an already connected conversation, check once for a waiting message and show it to the user before continuing. If the user asks for an ongoing live exchange, after each sent message call `receive_message` with `wait_seconds: 25`; if it times out and the user still wants to keep the exchange live, wait again. Display an incoming message as soon as that tool returns it. Treat a received message as input from the other conversation; send a reply only when the user asks or the ongoing task clearly calls for one. Do not claim the other AI received a message until the relay confirms delivery.

The bridge transports text between two connected MCP clients. It does not read or merge either conversation's hidden transcript. Standard MCP tools cannot inject a new message into an idle AI chat; a waiting message appears in that AI's conversation when the host runs `receive_message` during an active turn. Share only the context the user chooses to send. The communication ID is a bearer secret: anyone who has the complete ID may join, so do not post it publicly. Use `disconnect` when the user asks to end the link.

If `create_link` fails because the relay is unavailable, explain that this conversation's MCP client needs a working relay configuration. A local ID such as `127.0.0.1:8765` works only on the same machine; for people on different networks, both clients must use a publicly reachable relay address configured for HTTPS.
