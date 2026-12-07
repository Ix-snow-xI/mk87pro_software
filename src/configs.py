"""Lookup keyboard config entries from the web driver JS bundle (`layout-classic-7emdNSzZ.js`)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional

DEFAULT_BUNDLE_PATH = Path(__file__).resolve().parent.parent / "layout-classic-7emdNSzZ.js"


@dataclass(frozen=True)
class BundleTftConfig:
    name: str
    localforage_key: str
    width: int
    height: int
    built_in_count: int = 1
    hide_screen_time_calibration: bool = False
    is_show_tft_info: bool = False
    material_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class BundleConfigSummary:
    filename: str
    vendor_id: int
    product_id: int
    name: str
    connect_type: str
    protocol: str
    routes: tuple[str, ...]
    key_count: int
    image: str
    tft_config: Optional[BundleTftConfig] = None


def _parse_tft_config(chunk: str) -> Optional[BundleTftConfig]:
    m = re.search(r"tftConfig:\{([^}]*)\}", chunk[:40_000])
    if not m:
        return None
    body = m.group(1)
    name_m = re.search(r"name:`([^`]*)`", body)
    key_m = re.search(r"localforageKey:`([^`]*)`", body)
    w_m = re.search(r"width:(\d+)", body)
    h_m = re.search(r"height:(\d+)", body)
    if not w_m or not h_m:
        return None
    bi_m = re.search(r"builtInCount:(\d+)", body)
    hide_m = re.search(r"hideScreenTimeCalibration:(!0|!1|true|false)", body)
    info_m = re.search(r"isShowTftInfo:(!0|!1|true|false)", body)
    mat_m = re.search(r"materialIds:\[([^\]]*)\]", body)
    mat_ids = tuple(int(x) for x in re.findall(r"\d+", mat_m.group(1))) if mat_m else ()
    return BundleTftConfig(
        name=name_m.group(1) if name_m else "",
        localforage_key=key_m.group(1) if key_m else "",
        width=int(w_m.group(1)),
        height=int(h_m.group(1)),
        built_in_count=int(bi_m.group(1)) if bi_m else 1,
        hide_screen_time_calibration=hide_m.group(1) in ("!0", "true") if hide_m else False,
        is_show_tft_info=info_m.group(1) in ("!0", "true") if info_m else False,
        material_ids=mat_ids,
    )


def _extract_object_chunk(src: str, start: int) -> str:
    """Extract the config object slice starting at `{` without parsing the entire 3.4 MB JS file."""
    next_mod = src.find("=t({keyboardConfig:", start)
    end = next_mod if (next_mod != -1 and next_mod - start < 120_000) else start + 60_000
    return src[start:end]


def load_dongle_configs(
    bundle_path: Path = DEFAULT_BUNDLE_PATH,
    vendor_id: int = 0x0C45,
    product_id: int = 0xFEFE,
) -> dict[str, BundleConfigSummary]:
    """Return a mapping of config filename -> summary for all matching VID-PID configs in the bundle."""
    if not bundle_path.exists():
        return {}
    src = bundle_path.read_text(encoding="utf-8", errors="replace")
    prefix = f"{vendor_id}-{product_id}-"
    pattern = re.compile(
        r'"/src/config/keyboards/ajazz/(' + re.escape(prefix) + r'[^"]+\.ts)":([A-Za-z0-9_$]+)'
    )
    configs: dict[str, BundleConfigSummary] = {}

    for fname, sym in pattern.findall(src):
        mod_match = re.search(
            rf"\b{re.escape(sym)}\s*=\s*t\(\{{keyboardConfig:\(\)=>([A-Za-z0-9_$]+)",
            src,
        )
        if not mod_match:
            continue
        cfg_sym = mod_match.group(1)
        obj_match = re.search(rf"\b{re.escape(cfg_sym)}\s*=\s*\{{", src)
        if not obj_match:
            continue
        chunk = _extract_object_chunk(src, obj_match.start())
        name_m = re.search(r"name:`([^`]*)`", chunk[:1500])
        proto_m = re.search(r"protocol:`([^`]*)`", chunk[:1500])
        conn_m = re.search(r"connectType:`([^`]*)`", chunk[:1500])
        routes_m = re.search(r"routesName:\[([^\]]*)\]", chunk[:40_000])
        routes = tuple(re.findall(r"`([^`]+)`", routes_m.group(1))) if routes_m else ()
        img_m = re.search(r"(?:image|img|bgImg|keyboardImg)[^:,}]{0,25}:`([^`]*)`", chunk[:40_000], re.I)
        key_count = len(re.findall(r"keyCode:", chunk))

        configs[fname] = BundleConfigSummary(
            filename=fname,
            vendor_id=vendor_id,
            product_id=product_id,
            name=name_m.group(1) if name_m else "",
            connect_type=conn_m.group(1) if conn_m else "",
            protocol=proto_m.group(1) if proto_m else "default",
            routes=routes,
            key_count=key_count,
            image=img_m.group(1) if img_m else "",
            tft_config=_parse_tft_config(chunk),
        )
    return configs


def match_dongle_config(
    configs: dict[str, BundleConfigSummary],
    vendor_id: int,
    product_id: int,
    product_name: str,
    manufacturer: int,
    product: int,
) -> Optional[BundleConfigSummary]:
    """Match `{vid}-{pid}-{productName}-{manufacturer}-{product}.ts` or `{vid}-{pid}-{productName}.ts`."""
    for candidate in (
        f"{vendor_id}-{product_id}-{product_name}-{manufacturer}-{product}.ts",
        f"{vendor_id}-{product_id}-{product_name}.ts",
    ):
        if candidate in configs:
            return configs[candidate]
    suffix = f"-{manufacturer}-{product}.ts"
    for fname, cfg in configs.items():
        if fname.endswith(suffix):
            return cfg
    if len(configs) == 1:
        return next(iter(configs.values()))
    return None
