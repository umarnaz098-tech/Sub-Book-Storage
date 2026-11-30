
import socket
import smtplib

from django.core.mail.backends.smtp import EmailBackend


class GmailIPv4EmailBackend(EmailBackend):
    """
    Gmail SMTP backend that connects through IPv4
    while preserving the original hostname for TLS verification.
    """

    def open(self):

        if self.connection:
            return False

        connection = None

        try:
            # Resolve Gmail hostname to IPv4
            server_ip = socket.gethostbyname(self.host)

            # Create SMTP connection
            connection = smtplib.SMTP(
                timeout=self.timeout
            )

            # Connect directly through IPv4
            connection.connect(
                server_ip,
                self.port
            )

            # Preserve hostname for TLS certificate verification
            connection._host = self.host

            # Enable secure TLS connection
            if self.use_tls:
                connection.starttls(
                    context=self.ssl_context
                )

            # Gmail authentication
            if self.username and self.password:
                connection.login(
                    self.username,
                    self.password
                )

            self.connection = connection

            return True

        except Exception:

            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

            if not self.fail_silently:
                raise

            return None
