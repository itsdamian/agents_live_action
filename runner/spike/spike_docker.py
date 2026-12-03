"""Task 1 spike（一次性，不進正式程式）：驗證 plan E7 的沙盒容器流程。

用法：python spike_docker.py [image]   （預設 alpine:3.20，需要映像檔內有 sh、tar、id）
驗證：
  A. 匿名 volume 掛 /workspace + 啟動前 put_archive 放檔，非 root(65534) 可讀寫
  B. tmpfs /tmp 可寫；根檔案系統唯讀；網路為 none
  C. exec_run（argv、不經 shell）能執行並取得結束碼
  D. 逾時 → kill 容器；auto_remove 後容器與匿名 volume 都消失
  E. sleep ttl 到期後容器自行消失（用 3 秒 ttl）
  F. 容器參數（cap_drop、no-new-privileges、mem、pids、labels）確實套用
"""
import io
import sys
import tarfile
import time

import docker
from docker.errors import NotFound

IMAGE = sys.argv[1] if len(sys.argv) > 1 else "alpine:3.20"
client = docker.from_env()
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def make_tar(files: dict[str, str]) -> bytes:
    """匿名 volume 的根目錄屬於 root 且無法在 put_archive 時改擁有者，
    所以檔案放在 65534 擁有的子目錄 src/（working_dir 也設為 /workspace/src）。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        d = tarfile.TarInfo("src")
        d.type = tarfile.DIRTYPE
        d.mode = 0o755
        d.uid = d.gid = 65534
        tf.addfile(d)
        for path, content in files.items():
            path = f"src/{path}"
            data = content.encode()
            ti = tarfile.TarInfo(path)
            ti.size = len(data)
            ti.mode = 0o644
            ti.uid = ti.gid = 65534
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def start(ttl: int = 60):
    # 匿名 volume 掛在 /workspace；用 create + put_archive + start，與 plan E7 一致
    c = client.containers.create(
        IMAGE,
        ["sleep", str(ttl)],
        network_mode="none",
        user="65534:65534",
        read_only=True,
        tmpfs={"/tmp": "size=64m"},
        mounts=[docker.types.Mount(target="/workspace", source=None, type="volume")],
        working_dir="/workspace/src",
        cap_drop=["ALL"],
        security_opt=["no-new-privileges"],
        mem_limit="256m",
        memswap_limit="256m",
        nano_cpus=int(1e9),
        pids_limit=64,
        environment={"ONLY": "this"},
        labels={"ala.runner": "1", "ala.spike": "1"},
        auto_remove=True,
    )
    return c


def volume_names(c) -> list[str]:
    c.reload()
    return [m["Name"] for m in c.attrs["Mounts"] if m["Type"] == "volume"]


def gone(cid: str, timeout: float = 10) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            client.containers.get(cid)
        except NotFound:
            return True
        time.sleep(0.3)
    return False


def volume_gone(name: str, timeout: float = 10) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            client.volumes.get(name)
        except NotFound:
            return True
        time.sleep(0.3)
    return False


# ---- A/B/C/F ----
c = start()
try:
    # put_archive 到匿名 volume 掛載點：容器建立後、啟動前
    try:
        ok = c.put_archive("/workspace", make_tar({"hello.txt": "hi\n"}))
        check("A1 put_archive 在啟動前寫入 /workspace（匿名 volume）", ok)
    except Exception as e:  # noqa: BLE001
        check("A1 put_archive 在啟動前寫入 /workspace（匿名 volume）", False, repr(e))
    c.start()
    vols = volume_names(c)
    check("A2 容器掛了匿名 volume", len(vols) == 1, str(vols))

    def ex(argv):
        r = c.exec_run(argv, user="65534:65534", workdir="/workspace/src", demux=False)
        return r.exit_code, (r.output or b"").decode(errors="replace").strip()

    code, out = ex(["cat", "/workspace/src/hello.txt"])
    check("A3 非 root 讀到放進去的檔案", code == 0 and out == "hi", f"code={code} out={out!r}")
    code, out = ex(["sh", "-c", "echo x > /workspace/src/w.txt && ls -n /workspace/src/w.txt"])
    check("A4 非 root 可寫 /workspace/src", code == 0, out)
    code, out = ex(["id", "-u"])
    check("A5 執行身分為 65534", out == "65534", out)
    code, out = ex(["sh", "-c", "echo t > /tmp/t.txt && cat /tmp/t.txt"])
    check("B1 tmpfs /tmp 可寫", code == 0 and out == "t", out)
    code, out = ex(["sh", "-c", "echo x > /etc/x"])
    check("B2 根檔案系統唯讀（寫 /etc 失敗）", code != 0, out)
    code, out = ex(["sh", "-c", "echo x > /opt/x"])
    check("B3 工作區外路徑不可寫", code != 0, out)
    code, out = ex(["sh", "-c", "wget -q -T 3 -O- http://1.1.1.1 2>&1 || echo NO_NET"])
    check("B4 無網路", "NO_NET" in out or code != 0, out[:80])
    code, out = ex(["env"])
    check("B5 環境變數只有指定的（無金鑰）", "ONLY=this" in out and "KEY" not in out, "")
    code, out = ex(["false"])
    check("C1 exec_run 取得非 0 結束碼", code == 1, f"code={code}")
    h = c.attrs["HostConfig"]
    check("F1 cap_drop ALL", h.get("CapDrop") == ["ALL"], str(h.get("CapDrop")))
    check("F2 no-new-privileges", "no-new-privileges" in (h.get("SecurityOpt") or [])
          or "no-new-privileges:true" in (h.get("SecurityOpt") or []), str(h.get("SecurityOpt")))
    check("F3 記憶體／pids／網路", h["Memory"] == 256 * 1024 * 1024 and h["PidsLimit"] == 64
          and h["NetworkMode"] == "none", f"mem={h['Memory']} pids={h['PidsLimit']} net={h['NetworkMode']}")
    check("F4 唯讀根", h["ReadonlyRootfs"] is True)
    check("F5 AutoRemove", h["AutoRemove"] is True)

    # ---- D：逾時 kill ----
    cid = c.id
    t0 = time.time()
    c.kill()
    check("D1 kill 後容器消失（auto_remove）", gone(cid), f"{time.time()-t0:.1f}s")
    vname = vols[0] if vols else ""
    check("D2 kill 後匿名 volume 也消失", volume_gone(vname) if vname else False, vname[:12])
except Exception as e:  # noqa: BLE001
    check("意外錯誤", False, repr(e))
    try:
        c.remove(force=True)
    except Exception:  # noqa: BLE001
        pass

# ---- E：ttl 到期自行消失 ----
c2 = start(ttl=3)
try:
    c2.start()
    cid2 = c2.id
    v2 = volume_names(c2)
    t0 = time.time()
    check("E1 sleep ttl 到期後容器自行消失", gone(cid2, 15), f"{time.time()-t0:.1f}s")
    check("E2 ttl 到期後匿名 volume 也消失", volume_gone(v2[0]) if v2 else False)
except Exception as e:  # noqa: BLE001
    check("E 意外錯誤", False, repr(e))

# 殘留檢查
left = client.containers.list(all=True, filters={"label": "ala.spike=1"})
check("Z 沒有殘留容器", not left, str([x.short_id for x in left]))

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} 通過")
sys.exit(1 if failed else 0)
