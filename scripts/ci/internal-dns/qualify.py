#!/usr/bin/env python3
"""Render the DNS bundle and exercise the deployed CoreDNS image in Docker."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from urllib.error import URLError
from urllib.request import urlopen

import yaml


ROOT = Path(__file__).resolve().parents[3]
BUNDLE = ROOT / "infra/internal-dns"
UPSTREAM = "10.96.0.10"
ZONE = "internal.cooked.beer."
ALIAS = "stackrox." + ZONE
TARGET = "central.stackrox.svc.cluster.local."
IPV4 = "192.0.2.20"
IPV6 = "2001:db8::20"
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
ALIAS_PATTERN = re.compile(rf"(?:{LABEL}\.)+internal\.cooked\.beer\.")
TARGET_PATTERN = re.compile(rf"{LABEL}\.{LABEL}\.svc\.cluster\.local\.")


def command(*args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess:
    result = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(args)} failed:\n{result.stdout}")
    return result


def render(path: Path) -> dict:
    cli = ["kustomize", "build"] if shutil.which("kustomize") else ["kubectl", "kustomize"]
    docs = yaml.safe_load_all(command(*cli, "--load-restrictor", "LoadRestrictionsNone", str(path)).stdout)
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in docs if doc}


def records(config: str) -> dict[str, str]:
    mappings = {}
    for number, line in enumerate(config.splitlines(), 1):
        fields = line.split("#", 1)[0].split()
        if not fields:
            continue
        if len(fields) != 6 or fields[:4] != ["rewrite", "stop", "name", "exact"]:
            raise ValueError(f"invalid private DNS mapping on line {number}: {line}")
        alias, target = fields[4:]
        if (len(alias) > 254
                or not ALIAS_PATTERN.fullmatch(alias) or not TARGET_PATTERN.fullmatch(target)
                or alias in mappings):
            raise ValueError(f"invalid or duplicate private DNS mapping on line {number}: {line}")
        mappings[alias] = target
    return mappings


def contract():
    foundation = render(BUNDLE / "foundation")
    resolver = render(BUNDLE / "resolver")
    flux = render(BUNDLE / "flux")
    production = render(ROOT / "clusters/home")
    active_infrastructure = render(ROOT / "clusters/home/infrastructure")
    # Only the two reviewed Flux owners may enter the production root.
    # Their child resources must not also be owned by the infrastructure root.
    assert set(flux) == {("Kustomization", "internal-dns-foundation"), ("Kustomization", "internal-dns")}
    enrolled = {key: doc for key, doc in production.items()
                if doc["metadata"].get("namespace") == "internal-dns"
                or doc["metadata"]["name"].startswith("internal-dns")}
    assert enrolled == flux
    assert all(doc["metadata"].get("namespace") != "internal-dns"
               and not doc["metadata"]["name"].startswith("internal-dns")
               for doc in active_infrastructure.values())

    for name, deps in (("internal-dns-foundation", {"cilium", "kyverno-policies"}),
                       ("internal-dns", {"internal-dns-foundation"})):
        spec = flux["Kustomization", name]["spec"]
        assert {ref["name"] for ref in spec["dependsOn"]} == deps
        assert spec["sourceRef"] == {"kind": "GitRepository", "name": "flux-system"}
    assert flux["Kustomization", "internal-dns"]["spec"]["wait"]
    assert flux["Kustomization", "internal-dns-foundation"]["spec"]["healthChecks"][0]["name"] == "internal-dns"

    namespace = foundation["Namespace", "internal-dns"]["metadata"]
    for mode in ("enforce", "audit", "warn"):
        assert namespace["labels"][f"pod-security.kubernetes.io/{mode}"] == "restricted"
    assert set(foundation) == {
        ("Namespace", "internal-dns"), ("ServiceAccount", "internal-dns"), ("CiliumNetworkPolicy", "internal-dns"),
    }
    assert foundation["ServiceAccount", "internal-dns"]["automountServiceAccountToken"] is False
    deployment = resolver["Deployment", "internal-dns"]["spec"]
    pod = deployment["template"]["spec"]
    labels = deployment["selector"]["matchLabels"]
    assert deployment["replicas"] == 2
    affinity = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert affinity == [{"topologyKey": "kubernetes.io/hostname", "labelSelector": {"matchLabels": labels}}]
    assert resolver["PodDisruptionBudget", "internal-dns"]["spec"] == {
        "minAvailable": 1, "selector": {"matchLabels": labels},
    }
    assert pod["serviceAccountName"] == "internal-dns" and pod["automountServiceAccountToken"] is False
    container, = pod["containers"]
    peer = yaml.safe_load((ROOT / "infra/cloudflared-mcp/deployment.yaml").read_text())
    reviewed = next(c["image"] for c in peer["spec"]["template"]["spec"]["containers"] if c["name"] == "coredns")
    assert container["image"] == reviewed and "@sha256:" in reviewed

    service = resolver["Service", "internal-dns"]["spec"]
    assert service["type"] == "ClusterIP" and service["selector"] == labels
    assert service["clusterIP"] == "10.96.0.53" and service["clusterIP"] != UPSTREAM
    port_map = {port["name"]: (str(port["containerPort"]), port["protocol"]) for port in container["ports"]}
    assert {(port["port"], port["protocol"]) for port in service["ports"]} == {
        (53, "UDP"), (53, "TCP"), (9153, "TCP"),
    }
    assert all(port_map[port["targetPort"]][1] == port["protocol"] for port in service["ports"])

    policy = foundation["CiliumNetworkPolicy", "internal-dns"]["spec"]
    assert policy["endpointSelector"]["matchLabels"] == {
        **labels, "io.cilium.k8s.policy.serviceaccount": pod["serviceAccountName"],
    }
    dns_rule, metrics_rule, probes_rule = policy["ingress"]
    assert set(dns_rule) == set(metrics_rule) == {"fromEndpoints", "toPorts"}
    zabbix, gatus, *media = dns_rule["fromEndpoints"]
    assert media == [{"matchLabels": {
        "io.kubernetes.pod.namespace": "media", "app": app,
        "io.cilium.k8s.policy.serviceaccount": "default",
    }} for app in ("jellyseerr", "radarr", "sonarr", "prowlarr")]
    assert set(zabbix["matchLabels"].values()) == {"zabbix", "zabbix-server", "zabbix-api-reader"}
    assert gatus["matchLabels"]["io.kubernetes.pod.namespace"] == "monitoring"
    assert gatus["matchLabels"]["app.kubernetes.io/name"] == "gatus"
    assert gatus["matchLabels"]["io.cilium.k8s.policy.serviceaccount"] == "default"
    assert metrics_rule["fromEndpoints"] == [zabbix]
    assert set(probes_rule) == {"fromEntities", "toPorts"} and probes_rule["fromEntities"] == ["host"]
    assert policy["egress"] == [{
        "toEndpoints": [{"matchLabels": {"io.kubernetes.pod.namespace": "kube-system", "k8s-app": "kube-dns"}}],
        "toPorts": [{"ports": [{"port": "53", "protocol": p} for p in ("UDP", "TCP")]}],
    }]
    for rule, names in ((dns_rule, ["dns-udp", "dns-tcp"]), (metrics_rule, ["metrics"]),
                        (probes_rule, ["health", "ready"])):
        port_group, = rule["toPorts"]
        assert set(port_group) == {"ports"}
        assert {(p["port"], p["protocol"]) for p in port_group["ports"]} == {port_map[n] for n in names}

    volume, = pod["volumes"]
    config_name = volume["configMap"]["name"]
    config = resolver["ConfigMap", config_name]
    assert config_name.startswith("internal-dns-config-") and config["immutable"]
    assert set(config["data"]) == {"Corefile", "private-rewrites.conf"}
    rewrites = config["data"]["private-rewrites.conf"]
    assert records(rewrites)[ALIAS] == TARGET
    for invalid in (rewrites * 2, f"rewrite stop name suffix {ALIAS} {TARGET}",
                    f"rewrite stop name exact {ALIAS} 192.0.2.10", "invalid"):
        try:
            records(invalid)
        except ValueError:
            continue
        raise AssertionError(f"accepted invalid DNS mapping: {invalid!r}")

    corefile = config["data"]["Corefile"]
    forwards = [line.split() for line in corefile.splitlines() if line.strip().startswith("forward ")]
    assert forwards == [["forward", ".", UPSTREAM, "{"]]
    assert re.search(r"^\s*except internal\.cooked\.beer$", corefile, re.M)
    with tempfile.TemporaryDirectory() as directory:
        candidate = Path(directory) / "resolver"
        shutil.copytree(BUNDLE / "resolver", candidate)
        source = candidate / "private-rewrites.conf"
        source.write_text(rewrites.replace(TARGET, "alternate.stackrox.svc.cluster.local."))
        updated = render(candidate)
        new_pod = updated["Deployment", "internal-dns"]["spec"]["template"]["spec"]
        new_name = new_pod["volumes"][0]["configMap"]["name"]
        assert new_name != config_name and updated["ConfigMap", new_name]["immutable"]
        source.write_text(rewrites)
        assert render(candidate) == resolver
    print("Enrolled Flux, DNS mapping, Cilium identity and Kubernetes Service contracts passed.")
    return pod, container, config["data"]


def fixture(work: Path):
    work.mkdir()
    (work / "Corefile").write_text(""".:53 {
    errors
    log
    file /etc/coredns/fixture.zone .
}
""")
    (work / "fixture.zone").write_text("""$TTL 30
. IN SOA ns.example.net. hostmaster.example.net. 1 60 60 60 30
. IN NS ns.example.net.
central.stackrox.svc.cluster.local. IN A 192.0.2.20
central.stackrox.svc.cluster.local. IN AAAA 2001:db8::20
alternate.stackrox.svc.cluster.local. IN A 192.0.2.21
kubernetes.default.svc.cluster.local. IN A 192.0.2.20
example.net. IN A 192.0.2.20
service. IN A 192.0.2.20
20.2.0.192.in-addr.arpa. IN PTR central.stackrox.svc.cluster.local.
""")


def runtime(work: Path, pod: dict, container: dict, config: dict):
    import dns.exception
    import dns.flags
    import dns.message
    import dns.name
    import dns.query
    import dns.rcode
    import dns.rdatatype
    import dns.resolver
    import dns.reversename

    prefix = "internal-dns-" + uuid.uuid4().hex[:10]
    network = prefix
    image = container["image"]
    command("docker", "pull", image)
    with ExitStack() as stack:
        command("docker", "network", "create", network)
        stack.callback(command, "docker", "network", "rm", network)

        def run(name, directory, *options):
            name = f"{prefix}-{name}"
            stack.callback(command, "docker", "rm", "-f", name, check=False)
            security = pod["securityContext"]
            capabilities = container["securityContext"]["capabilities"]
            cap_args = [arg for action, values in capabilities.items()
                        for cap in values for arg in (f"--cap-{action}", cap)]
            command("docker", "run", "-d", "--name", name, "--network", network,
                    "--user", f'{security["runAsUser"]}:{security["runAsGroup"]}',
                    *cap_args, "--security-opt", "no-new-privileges", "--read-only",
                    "--mount", f"type=bind,src={directory},dst=/etc/coredns,readonly",
                    *options, image, *container["args"])
            return name

        def port(name, container_port):
            result = command("docker", "port", name, container_port, check=False)
            if result.returncode:
                raise RuntimeError(result.stdout + command("docker", "logs", name).stdout)
            return int(result.stdout.strip().rsplit(":", 1)[1])

        def check_http(name, container_port, path, expected):
            host_port = port(name, f"{container_port}/tcp")
            deadline = time.monotonic() + 15
            while True:
                try:
                    with urlopen(f"http://127.0.0.1:{host_port}/{path}", timeout=2) as response:
                        assert expected in response.read().decode()
                    return
                except (URLError, OSError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError(command("docker", "logs", name).stdout)
                    time.sleep(0.5)

        def wait_for_exit(name, expected):
            try:
                status = command("docker", "wait", name, timeout=40)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError(command("docker", "logs", name).stdout) from error
            output = command("docker", "logs", name).stdout
            assert status.stdout.strip() != "0" and expected in output, output

        def query(port_number, name, rr="A", *, tcp=False, rdclass="IN", status="NOERROR"):
            request = dns.message.make_query(name, rr, rdclass=rdclass)
            transport = dns.query.tcp if tcp else dns.query.udp
            response = transport(request, "127.0.0.1", port=port_number, timeout=16)
            assert response.rcode() == dns.rcode.from_text(status), response
            assert response.question == request.question, response
            return response

        def answer(port_number, name, rr, value, **options):
            response = query(port_number, name, rr, **options)
            rrset, = response.answer
            assert rrset.name.to_text().lower() == name.lower() and rrset.rdtype == dns.rdatatype.from_text(rr)
            assert [record.to_text() for record in rrset] == [value], response

        def missing(port_number, name, **options):
            response = query(port_number, name, status="NXDOMAIN", **options)
            assert not response.answer and response.flags & dns.flags.AA, response
            soa, = response.authority
            assert soa.name.to_text() == ZONE and soa.rdtype == dns.rdatatype.SOA, response

        source = work / "upstream"
        fixture(source)
        upstream = run("upstream", source)
        address = command("docker", "inspect", "--format",
                          "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", upstream).stdout.strip()
        deployed = config["Corefile"].replace(f"forward . {UPSTREAM} {{", f"forward . {address}:53 {{")
        assert deployed != config["Corefile"]

        def resolver(name, corefile=deployed, rewrites=config["private-rewrites.conf"], publish=True):
            directory = work / name
            directory.mkdir()
            (directory / "Corefile").write_text(corefile)
            (directory / "private-rewrites.conf").write_text(rewrites)
            ports = [arg for endpoint in ("53/udp", "53/tcp", "8080/tcp", "8181/tcp", "9153/tcp")
                     for arg in ("-p", f"127.0.0.1::{endpoint}")] if publish else []
            name = run(name, directory, *ports)
            if publish:
                check_http(name, 8181, "ready", "OK")
            return name

        stable = resolver("stable")
        check_http(stable, 8080, "health", "OK")
        check_http(stable, 9153, "metrics", "coredns_build_info")
        udp = port(stable, "53/udp")
        tcp = port(stable, "53/tcp")
        answer(tcp, ALIAS, "A", IPV4, tcp=True)
        answer(udp, ALIAS.upper(), "AAAA", IPV6)
        answer(tcp, ALIAS, "AAAA", IPV6, tcp=True)
        answer(udp, ALIAS, "A", IPV4)
        answer(tcp, "kubernetes.default.svc.cluster.local.", "A", IPV4, tcp=True)
        answer(udp, "service.", "A", IPV4)
        answer(udp, "example.net.", "A", IPV4)
        assert not query(udp, "example.net.", "AAAA").answer
        assert query(udp, str(dns.reversename.from_address(IPV4)), "PTR").answer

        client = dns.resolver.Resolver(configure=False)
        client.nameservers = ["127.0.0.1"]
        client.port = udp
        client.ndots = 5
        client.search = [dns.name.from_text(suffix) for suffix in
                         ("default.svc.cluster.local.", "svc.cluster.local.", "cluster.local.")]
        assert client.resolve("kubernetes", search=True)[0].address == IPV4
        assert client.resolve(ALIAS.rstrip("."), search=True)[0].address == IPV4

        for name in ("missing." + ZONE, ZONE, "child." + ALIAS):
            missing(udp, name, rr="AAAA")
            missing(tcp, name.upper(), rr="TXT", tcp=True)
        missing(udp, "chaos." + ZONE, rr="TXT", rdclass="CH")

        # Correlate each request with the controlled upstream's query log.
        # Unique names avoid ambiguity with earlier requests and health checks.
        for transport, port_number in (("udp", udp), ("tcp", tcp)):
            options = {"tcp": transport == "tcp"}
            for rr, name in (
                ("A", f"negative-a-{transport}-{prefix}." + ZONE),
                ("AAAA", f"negative-aaaa-{transport}-{prefix}." + ZONE),
                ("TXT", f"negative-txt-{transport}-{prefix}." + ZONE),
                ("A", ZONE),
                ("A", f"MiXeD-{transport}-{prefix}." + ZONE.upper()),
            ):
                missing(port_number, name, rr=rr, **options)
            # Positive controls establish that the upstream log observes both
            # transports and that the alias is rewritten before forwarding.
            before = command("docker", "logs", upstream).stdout.lower()
            answer(port_number, ALIAS, "A", IPV4, **options)
            answer(port_number, "example.net.", "A", IPV4, **options)
            deadline = time.monotonic() + 5
            while True:
                after = command("docker", "logs", upstream).stdout.lower()
                assert after.startswith(before), "upstream log changed unexpectedly"
                delta = after[len(before):]
                if all(re.search(rf'\s{re.escape(name)}\s{transport}\s', delta)
                       for name in (TARGET, "example.net.")):
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError(f"missing {transport} upstream positive controls: {delta}")
                time.sleep(0.1)
        print("Private DNS negative matrix and upstream TCP/UDP positive controls passed.")

        command("docker", "pause", upstream)
        try:
            missing(udp, "outage." + ZONE)
            query(udp, ALIAS, status="SERVFAIL")
            query(tcp, "example.net.", tcp=True, status="SERVFAIL")
        finally:
            command("docker", "unpause", upstream)
        # The serving process must recover without restart or a config change.
        deadline = time.monotonic() + 20
        while True:
            try:
                answer(udp, ALIAS, "A", IPV4)
                break
            except (AssertionError, dns.exception.Timeout):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)

        log = command("docker", "logs", upstream).stdout.lower()
        assert TARGET in log and "example.net." in log and f'{ALIAS}default.svc.cluster.local.' in log, log
        # A search-expanded name under cluster.local is ordinary Kubernetes DNS.
        assert not re.search(rf'\s[\w.\-]*{re.escape(ZONE)}\s', log), log

        bad = resolver("invalid", corefile=deployed.replace("    errors\n", "    invalid-directive\n"), publish=False)
        wait_for_exit(bad, "invalid-directive")
        loop = resolver("loop", corefile=deployed.replace(f"{address}:53", "127.0.0.1:53"), publish=False)
        wait_for_exit(loop, "Loop (")

        changed = config["private-rewrites.conf"].replace(TARGET, "alternate.stackrox.svc.cluster.local.")
        candidate = resolver("candidate", rewrites=changed)
        answer(port(candidate, "53/tcp"), ALIAS, "A", "192.0.2.21", tcp=True)
        command("docker", "rm", "-f", candidate)
        reverted = resolver("rollback")
        answer(port(reverted, "53/tcp"), ALIAS, "A", IPV4, tcp=True)
        missing(port(reverted, "53/udp"), "rollback." + ZONE)
        print("Pinned CoreDNS passed UDP/TCP, A/AAAA, search, reverse and public forwarding, local NXDOMAIN, "
              "outage and recovery, invalid configuration, startup loop and rollback checks.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", action="store_true", help="also run the pinned image in Docker")
    args = parser.parse_args()
    rendered = contract()
    if args.runtime:
        with tempfile.TemporaryDirectory(prefix="internal-dns-") as directory:
            work = Path(directory).resolve()
            work.chmod(0o755)
            runtime(work, *rendered)
