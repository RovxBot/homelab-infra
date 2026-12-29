#!/usr/bin/env python3
"""Disposable exact-image TLS listener, SNI/Host and projected rotation fixture.
No production credentials, apps, addresses or network access are used.
"""
from pathlib import Path
import os
import subprocess
import tempfile
import time
import uuid

import yaml

ROOT = Path(__file__).resolve().parents[2]

def run(*args, check=True):
    return subprocess.run(args, check=check, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=120)

def ca(directory, label):
    cert, key = directory / f"{label}.crt", directory / f"{label}.key"
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
        "-subj", f"/CN={label}", "-keyout", str(key), "-out", str(cert))
    cert.chmod(0o644)
    return cert, key

def leaf(directory, host, authority, key):
    fqdn = f"{host}.internal.cooked.beer"
    target = directory / host
    target.mkdir(exist_ok=True)
    target.chmod(0o755)
    ext = directory / "extensions"
    ext.write_text(f"subjectAltName=DNS:{fqdn}\nextendedKeyUsage=serverAuth\n")
    csr, private, cert = target / "request.csr", target / "tls.key", target / "tls.crt"
    run("openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes",
        "-subj", f"/CN={fqdn}", "-keyout", str(private), "-out", str(csr))
    run("openssl", "x509", "-req", "-in", str(csr), "-CA", str(authority),
        "-CAkey", str(key), "-CAcreateserial", "-days", "1", "-extfile", str(ext),
        "-out", str(cert))
    # These are synthetic, temporary fixture keys only. Production mounts use 0440.
    private.chmod(0o644)
    cert.chmod(0o644)

def main(bundle):
    deployment = next(d for d in yaml.safe_load_all((bundle / "workload.yaml").read_text()) if d["kind"] == "Deployment")
    container_spec = deployment["spec"]["template"]["spec"]["containers"][0]
    image = container_spec["image"]
    ports = {p["name"].removesuffix("-tls"): p["containerPort"] for p in container_spec["ports"]}
    container = "media-tls-test-" + uuid.uuid4().hex[:10]
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        directory.chmod(0o755)
        # Only synthetic CA certificates are mounted; private CA keys remain outside.
        tls = directory / "tls"
        tls.mkdir(mode=0o755)
        ca1, key1 = ca(directory, "fixture-ca")
        ca2, key2 = ca(directory, "rotation-ca")
        for cert in (ca1, ca2):
            (tls / cert.name).write_bytes(cert.read_bytes())
        for host in ports:
            leaf(tls, host, ca1, key1)
        cmd = ["docker", "run", "--name", container, "--detach", "--network", "none",
               "--read-only", "--user", "101:101", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges",
               "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=64m",
               "--mount", f"type=bind,src={bundle},dst=/etc/media-proxy,readonly",
               "--mount", f"type=bind,src={tls},dst=/etc/media-tls,readonly",
               "--env", "CURL_CA_BUNDLE=/etc/media-tls/fixture-ca.crt",
               "--entrypoint", "/usr/sbin/nginx", image, "-c", "/etc/media-proxy/nginx.conf", "-g", "daemon off;"]
        try:
            run(*cmd)
            for _ in range(20):
                readiness = run("docker", "exec", container, "/bin/sh", "/etc/media-proxy/readiness.sh", check=False)
                if readiness.returncode == 0:
                    break
                time.sleep(1)
            else:
                raise RuntimeError("TLS readiness failed: " + readiness.stderr)
            def request(host, port, *extra, check=True):
                fqdn = f"{host}.internal.cooked.beer"
                return run("docker", "exec", container, "curl", "--noproxy", "*",
                           "--silent", "--show-error", "--max-time", "3", "--output", "/dev/null",
                           "--write-out", "%{http_code}", "--resolve", f"{fqdn}:{port}:127.0.0.1",
                           *extra, f"https://{fqdn}:{port}/__media_tls_ready", check=check)
            for host, port in ports.items():
                # Dedicated LAN fixture has only one port and must reject all other hosts.
                other = next((n for n in ports if n != host), "radarr")
                assert request(host, port).stdout == "204", host
                assert request(host, port, "--header", f"Host: {other}.internal.cooked.beer").stdout == "421", host
                assert request(other, port, check=False).returncode != 0, host
            # Changing the projected leaf and key requires no proxy restart.
            host = next(iter(ports))
            leaf(tls, host, ca2, key2)
            assert request(host, ports[host], "--cacert", "/etc/media-tls/rotation-ca.crt").stdout == "204"
            assert request(host, ports[host], check=False).returncode != 0
            print(f"Exact-image TLS ({bundle.name}): {len(ports)} valid listeners, "
                  f"{len(ports)} cross-Host denials, {len(ports)} cross-SNI denials, live rotation passed.")
        finally:
            run("docker", "rm", "-f", container, check=False)

if __name__ == "__main__":
    main(ROOT / "infra/media-internal/proxy")
    main(ROOT / "infra/media-internal/lan")
