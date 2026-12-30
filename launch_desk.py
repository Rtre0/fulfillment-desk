import sys, runpy, threading, http.client, time, webbrowser
url = "http://127.0.0.1:18726/"
def ready():
    conn = http.client.HTTPConnection("127.0.0.1",18726,timeout=2)
    try:
        conn.request("GET","/health")
        res = conn.getresponse()
        return res.status == 200 and res.read(100).startswith(b"orders-flow-")
    except OSError:
        return False
    finally:
        conn.close()
def show():
    for _ in range(60):
        if ready():
            print("Ready:",url,flush=True)
            if "--no-browser" not in sys.argv:
                webbrowser.open(url)
            return
        time.sleep(.5)
    print("Service did not respond:",url)
if ready():
    show()
else:
    threading.Thread(target=show,daemon=True).start()
    runpy.run_path("server.py",run_name="__main__")
