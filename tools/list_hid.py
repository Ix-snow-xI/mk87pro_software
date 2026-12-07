import traceback

try:
    import hid
    for d in hid.enumerate():
        print(f"{d.get('vendor_id', 0):04x}:{d.get('product_id', 0):04x}  "
              f"usage_page={d.get('usage_page') or 0:#06x} usage={d.get('usage') or 0:#04x}  "
              f"iface={d.get('interface_number', -1)}  "
              f"{d.get('manufacturer_string', '')} / {d.get('product_string', '')}")
except Exception:
    traceback.print_exc()

input("\nPress Enter to close...")