"""Frame the face in a single-character reference at its original resolution."""


def portrait_crop(image):
    """Frame a centered full-body reference, allowing for blank space above the head."""
    from PIL import ImageFilter, ImageOps

    image = ImageOps.exif_transpose(image)
    width, height = image.size
    if height <= width:  # Older references may already be square portraits.
        return image

    # Find the first strong detail in the central third. Ignore the filter's
    # one-pixel border and leave a little space above hair or hats.
    preview = image.convert("L").resize((96, 144))
    edges = preview.filter(ImageFilter.FIND_EDGES).point(lambda value: 255 if value > 60 else 0)
    detail = edges.crop((32, 1, 64, 48)).getbbox()
    if not detail:
        return image
    crown = detail[1] + 1
    # Reviewers can also choose close-ups or busy scenes. If details at head
    # height extend beyond the expected crop, keep the whole identity image.
    band = edges.crop((1, 1, 95, crown + 18)).getbbox()
    if band[0] < 24 or band[2] > 70:
        return image
    top = max(0, round(crown * height / 144) - height // 24)
    side = max(1, round(height * 0.30))
    # A waist-up candidate has a wider head near the top of the frame.
    # With deep headroom (a seated figure), the band can include the shoulders.
    if crown < preview.height // 8:
        head_width = (band[2] - band[0]) * width / preview.width
        side = max(side, round(1.8 * head_width))
    side = min(width, height - top, side)
    left = (width - side) // 2
    return image.crop((left, top, left + side, top + side))
