"""test_client_items3.py with requests disabled (client.py's urllib fallback).
    python test_client_items3_urllib.py <dir containing client.py>"""
import os, runpy, sys
os.environ["LOADCAP_NO_REQUESTS"] = "1"
sys.argv[0] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_client_items3.py")
runpy.run_path(sys.argv[0], run_name="__main__")
