import traceback

try:
    import hid
    for d in hid.enumerate():
        print(f"{d['vendor_id']:04x}:{d['product_id']:04x}  "
              f"usage_page={d['usage_page']:#06x} usage={d['usage']:#04x}  "
              f"iface={d['interface_number']}  "
              f"{d['manufacturer_string']} / {d['product_string']}")
except Exception:
    traceback.print_exc()

input("\nPress Enter to close...")