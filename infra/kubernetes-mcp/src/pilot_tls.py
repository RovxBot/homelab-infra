"""Reload the pilot's projected TLS keypair without restarting its ASGI app."""
import asyncio
import logging
import ssl
from datetime import datetime, timezone

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm

logger = logging.getLogger(__name__)


class PilotTLS:
    def __init__(self, directory, hostname):
        self.directory = directory
        self.hostname = hostname
        self.generation = (directory / '..data').readlink()
        self.context = self._load(self.generation)
        self.listener = self.context
        self.listener.sni_callback = self._select_context
        self.reload_failed = False

    def _load(self, generation):
        # Resolve the generation once so the certificate and key come from the
        # same Kubernetes AtomicWriter update, even during a symlink swap.
        directory = self.directory / generation
        chain = directory / 'tls.crt'
        leaf = x509.load_pem_x509_certificate(chain.read_bytes())
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if list(names) != [x509.DNSName(self.hostname)]:
            raise ValueError('Unexpected pilot certificate SAN')
        if not leaf.not_valid_before_utc <= datetime.now(timezone.utc) < leaf.not_valid_after_utc:
            raise ValueError('Pilot certificate is outside its validity period')
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        # Python exposes ticket controls but no TLS 1.2 session-ID cache
        # switch. Require TLS 1.3 so every connection sees the current leaf.
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.options |= ssl.OP_NO_TICKET
        context.num_tickets = 0
        context.load_cert_chain(chain, directory / 'tls.key', password='')
        return context

    def _select_context(self, connection, server_name, initial_context):
        # OpenSSL also invokes this for a ClientHello without SNI (kubelet).
        # Clients still verify their hostname and the app still checks Host.
        connection.context = self.context

    def reload(self):
        try:
            generation = (self.directory / '..data').readlink()
            if generation != self.generation:
                self.context = self._load(generation)
                self.generation = generation
                logger.info('Reloaded pilot TLS certificate')
        except (OSError, ValueError, UnsupportedAlgorithm, x509.ExtensionNotFound, x509.DuplicateExtension):
            if not self.reload_failed:
                logger.warning('Pilot TLS reload failed. Retaining the previous certificate')
            self.reload_failed = True
        else:
            self.reload_failed = False

    async def watch(self, interval=5):
        while True:
            await asyncio.sleep(interval)
            await asyncio.to_thread(self.reload)
