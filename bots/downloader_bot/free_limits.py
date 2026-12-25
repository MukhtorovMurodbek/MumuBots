# What a download is limited to for somebody who has never donated (the operator, 2026-12-25): from any
# site, a video of at most 720p and 3 minutes. Any donation, once, of any size, to any of the bots, lifts
# both for good: 1080p, and any length the bot takes (DBOT_MAX_DURATION_SECONDS). The size limit is
# another matter and the same for everybody (large_files.py).
#
# - **How a video over them can still be had without a donation:** as a large download, on its terms
#   (large_files.py): one of the week's free ones, then ⚡. The operator gave everybody those two "of any
#   size" the day before, and a file that big is nearly always longer or sharper than this, so holding
#   them to these limits would have left them unusable. So one rule covers it: over 48 MB, over 720p or
#   over 3 minutes is a large download.
# - **720p where there is a choice.** The best version of at most 720p (the shorter side of the picture)
#   is taken. A site or a route that gives one version only gives that one, whatever it is: nothing is
#   refused for its quality, and nothing is re-encoded.
# - **The length** is read before fetching where the route says it, and from the file otherwise.
# - **Not limited:** photos, the sound alone (it is no video), and the operator's own accounts.
# - **In a group** it is the person who posted the link who counts; in a channel, whoever added the bot
#   (a channel from before that was kept is not limited).
#
# A download made under these limits carries a mark on its link (bot.py's _FREE_MARK), so its stored file
# id is its own: a 720p copy is never sent to a donor as the best there is, nor a donor's 1080p or
# ten-minute copy to somebody without a donation.
import os

HEIGHT = max(144, int(os.environ.get("DBOT_FREE_HEIGHT") or 720))
SECONDS = max(1, int(os.environ.get("DBOT_FREE_SECONDS") or 180))
MINUTES = max(1, SECONDS // 60)


# Whether a video this long is over the free length; a length nobody knows (0, None) is not. A second of
# grace: a clip of three minutes is often 180.4 seconds long.
def too_long(seconds) -> bool:
    return isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds >= SECONDS + 1
