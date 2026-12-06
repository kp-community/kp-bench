"""Minimal image I/O: uncompressed TGA read/write, PNG write, box downscale. Standard library only.

Images are held as Image(w, h, rgb): rgb is bytes, 3 bytes per pixel, rows top to bottom.
"""
import struct
import zlib


class ImageError(ValueError):
    pass


class Image:
    __slots__ = ("w", "h", "rgb")

    def __init__(self, w, h, rgb):
        if len(rgb) != w * h * 3:
            raise ImageError("pixel data is %d bytes, expected %d for %dx%d" % (len(rgb), w * h * 3, w, h))
        self.w = w
        self.h = h
        self.rgb = bytes(rgb)

    def __eq__(self, other):
        return isinstance(other, Image) and (self.w, self.h, self.rgb) == (other.w, other.h, other.rgb)

    def __hash__(self):
        return hash((self.w, self.h, self.rgb))


def read_tga(path):
    """Reads an uncompressed 24- or 32-bit true-colour TGA (either row order). Anything else is refused."""
    with open(path, "rb") as f:
        d = f.read()
    return parse_tga(d, path)


def parse_tga(d, name="<tga>"):
    if len(d) < 18:
        raise ImageError("%s: too short for a TGA" % name)
    idlen, cmap, itype = d[0], d[1], d[2]
    w = d[12] | d[13] << 8
    h = d[14] | d[15] << 8
    bpp = d[16]
    desc = d[17]
    if cmap != 0 or itype != 2 or bpp not in (24, 32):
        raise ImageError("%s: only uncompressed 24/32-bit true-colour TGA is supported (type %d, %d bpp)" % (name, itype, bpp))
    if w <= 0 or h <= 0:
        raise ImageError("%s: empty image" % name)
    bytes_px = bpp // 8
    off = 18 + idlen
    need = w * h * bytes_px
    if len(d) < off + need:
        raise ImageError("%s: truncated (%d of %d pixel bytes)" % (name, max(0, len(d) - off), need))
    src = d[off:off + need]
    stride = w * bytes_px
    rows = [src[i * stride:(i + 1) * stride] for i in range(h)]
    if not desc & 0x20:                  # bottom-up: flip
        rows.reverse()
    rgb = bytearray(w * h * 3)
    flat = b"".join(rows)
    # file order is B, G, R[, A]
    rgb[0::3] = flat[2::bytes_px]
    rgb[1::3] = flat[1::bytes_px]
    rgb[2::3] = flat[0::bytes_px]
    return Image(w, h, bytes(rgb))


def tga_bytes(img):
    """24-bit uncompressed bottom-up TGA, the layout the capture DLL writes."""
    hdr = bytearray(18)
    hdr[2] = 2
    hdr[12], hdr[13] = img.w & 255, img.w >> 8
    hdr[14], hdr[15] = img.h & 255, img.h >> 8
    hdr[16] = 24
    stride = img.w * 3
    bgr = bytearray(len(img.rgb))
    bgr[0::3] = img.rgb[2::3]
    bgr[1::3] = img.rgb[1::3]
    bgr[2::3] = img.rgb[0::3]
    rows = [bytes(bgr[i * stride:(i + 1) * stride]) for i in range(img.h)]
    rows.reverse()
    return bytes(hdr) + b"".join(rows)


def write_tga(path, img):
    with open(path, "wb") as f:
        f.write(tga_bytes(img))


def _chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def png_bytes(img, level=6):
    """8-bit RGB PNG, no filtering (each row stored raw, then deflated)."""
    stride = img.w * 3
    raw = b"".join(b"\x00" + img.rgb[i * stride:(i + 1) * stride] for i in range(img.h))
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", img.w, img.h, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw, level))
            + _chunk(b"IEND", b""))


def write_png(path, img):
    with open(path, "wb") as f:
        f.write(png_bytes(img))


def read_png(data):
    """Reads back the PNGs this module writes (8-bit RGB, filter 0); used by the tests."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ImageError("not a PNG")
    pos = 8
    idat = b""
    w = h = 0
    while pos < len(data):
        n, = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + n]
        crc, = struct.unpack(">I", data[pos + 8 + n:pos + 12 + n])
        if crc != zlib.crc32(tag + body) & 0xFFFFFFFF:
            raise ImageError("bad PNG chunk CRC")
        if tag == b"IHDR":
            w, h, depth, ctype, _, _, _ = struct.unpack(">IIBBBBB", body)
            if (depth, ctype) != (8, 2):
                raise ImageError("only 8-bit RGB PNG")
        elif tag == b"IDAT":
            idat += body
        pos += 12 + n
    raw = zlib.decompress(idat)
    stride = w * 3
    rows = []
    for i in range(h):
        row = raw[i * (stride + 1):(i + 1) * (stride + 1)]
        if row[0] != 0:
            raise ImageError("unsupported PNG filter")
        rows.append(row[1:])
    return Image(w, h, b"".join(rows))


def downscale(img, factor):
    """Box-filter downscale by an integer factor (edge remainders are dropped)."""
    if factor <= 1:
        return img
    ow, oh = img.w // factor, img.h // factor
    if ow < 1 or oh < 1:
        raise ImageError("image smaller than the scale factor")
    stride = img.w * 3
    n = factor * factor
    out = bytearray(ow * oh * 3)
    for oy in range(oh):
        rows = [img.rgb[(oy * factor + k) * stride:(oy * factor + k + 1) * stride] for k in range(factor)]
        for c in range(3):
            # sum factor source rows, then factor neighbouring columns
            cols = [r[c::3][:ow * factor] for r in rows]
            vsum = [sum(t) for t in zip(*cols)]
            hsum = [sum(t) for t in zip(*[vsum[k::factor] for k in range(factor)])]
            out[oy * ow * 3 + c:(oy + 1) * ow * 3:3] = bytes((v + n // 2) // n for v in hsum)
    return Image(ow, oh, bytes(out))
