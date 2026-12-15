"""One argparse parser for the watcher CLIs: usage errors exit 2 with a plain message."""
import argparse
import sys


def make_parser_class(prog_label=None, usage_on_error=True):
    """Return an ArgumentParser subclass whose error() prints to stderr and exits 2.

    With usage_on_error the usage line comes first and the message reads
    "<prog_label>: error: <message>"; without it the message reads "error: <message>".
    The class is also valid as an add_subparsers parser_class.
    """

    class _Parser(argparse.ArgumentParser):
        def error(self, message):
            if usage_on_error:
                self.print_usage(sys.stderr)
                print(f"{prog_label}: error: {message}", file=sys.stderr)
            else:
                print(f"error: {message}", file=sys.stderr)
            sys.exit(2)

    return _Parser
