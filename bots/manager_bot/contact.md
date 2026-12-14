# contact.py

[↑ ManagerBot](README.md)

Since 3.0.0 ManagerBot is also the family's contact bot: anybody who is not an operator can write
to it, and the message reaches the operator without the operator's own account being shown. The
pattern is the one LiveGram-style feedback bots use, cut down to what is needed now.

**Nothing is stored.** The sender's id travels inside the copied message itself, as the callback
data of its 👤 button. A reply from the operator is a Telegram reply to that copy, and Telegram
hands the bot the replied-to message with its keyboard, so the id is read back from there. No
table, no persistence: the conversation exists only in the two Telegram chats.

## `allowed()`

A per-sender limit, in memory: at most MBOT_CONTACT_PER_MINUTE (5) messages a minute and
MBOT_CONTACT_PER_HOUR (30) an hour reach the operator. It keeps the operator's chat usable if
somebody floods the bot. The table is capped at SENDERS_KEPT senders, oldest dropped first, so
it cannot grow without bound; a restart forgets it, which only loosens the limit for a moment.

## `_tell_too_fast()`

Over the limit, the sender is told once a minute at most, not on every message.

## `sender_label()`

The 👤 button: the name (cut to NAME_CHARS), the @username if any, and the id. The operator sees
who wrote without anything being written down.

## `sender_of()`

The sender id behind a reply, read from the replied-to message's 👤 button; None when the reply
is to anything else (a status board, a report), so those replies go on to the usual handlers.

## `from_stranger()`

Called from bot.strangers_stop_here() for every update that is not from an operator, which then
stops the update whatever happens here.

- A button tap is answered and dropped: a stranger has no buttons of this bot.
- Only private chats. In a group the bot stays silent.
- /privacy gets the privacy text; any other command gets the welcome.
- Anything else is copied (copy_message, so it arrives as the operator would see it, with no
  "forwarded from" that a sender's privacy settings may hide anyway) to every operator, with the
  👤 button. Then a 👌 reaction tells the sender it arrived; where a reaction cannot be set, a
  short text does.
- Edits are not followed: an edited message is a new update with no `message`, and is dropped.

## `operator_reply()`

Group -50, after the wall and before everything else: an operator's reply to a copied message is
copied to that sender (again copy_message, so the operator's name is not shown), and the update
stops there. A command sent as a reply is left alone. A sender who has blocked the bot gets the
operator a one-line explanation.

## `sender_button()`

Tapping the 👤 button explains how to answer.
