# What a download is limited to for somebody who has never donated: from any site, a video of at most 720p and 3
# minutes.
import os

HEIGHT = max(144, int(os.environ.get("DBOT_FREE_HEIGHT") or 720))
SECONDS = max(1, int(os.environ.get("DBOT_FREE_SECONDS") or 180))
MINUTES = max(1, SECONDS // 60)


# Whether a video this long is over the free length; a length nobody knows (0, None) is not.
def too_long(seconds) -> bool:
    return isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds >= SECONDS + 1
