"""Application component; no entry-point imports."""


def _best_image(node):
    """The largest thumbnail of one entry, or its direct image URL."""
    thumbs = [t for t in (node.get("thumbnails") or []) if t.get("url")]
    if thumbs:
        # yt-dlp orders thumbnails worst -> best, but the order is not
        # guaranteed, so pick by area rather than by position.
        # yt-dlp вкладає мініатюри від гіршої до кращої, але порядок не
        # гарантований — тому беремо за площею, а не за позицією.
        thumbs.sort(key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
        return thumbs[-1]["url"]
    return node.get("display_url") or node.get("thumbnail")


def photos_from_dump(data):
    """Image URLs out of a yt-dlp JSON dump, in the order of the post."""
    if not isinstance(data, dict):
        return []
    entries = data.get("entries")
    nodes = entries if isinstance(entries, list) and entries else [data]
    photos = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        # An entry that does have formats is a video — it belongs to the video
        # path, and coming through here it would arrive as a still frame.
        # Елемент, у якого формати є, — це відео: воно належить відео-шляху,
        # а через цей шлях приїхало б стоп-кадром.
        if node.get("formats") or str(node.get("url") or "").endswith(".mp4"):
            continue
        link = _best_image(node)
        if link and link not in photos:
            photos.append(link)
    return photos
