"""Suppress raw upstream packets, identities, keys and exception text."""
class RedactedLogger:
    def debug(self, *args, **kwargs): pass
    info = warning = error = exception = critical = debug

def private_logger():
    return RedactedLogger()
