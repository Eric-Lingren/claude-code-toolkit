"""Shared pieces of the watcher panes (the queue panes).

table(header, cells, empty)
                      header, a solid rule, then one line per row; first column right-aligned
                      (the pick number), the rest left-aligned, each padded to its widest cell.
                      With no cells, the empty text stands in as the first row.
fmt_wait(minutes)     "45m" or "2h05m".
pick_index(line)      1-9 for a typed pick number, 1 for a bare Enter, None for anything else.
"""

MAX_PICK = 9  # ready rows get a pick number 1-9


def fmt_wait(minutes):
    minutes = max(0, int(minutes))
    return f"{minutes // 60}h{minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def table(header, cells, empty="(queue empty)"):
    widths = [max(len(str(c[i])) for c in [header] + list(cells)) for i in range(len(header))]

    def line(values):
        first, *rest = (str(v) for v in values)
        return "  ".join([f"{first:>{widths[0]}}"] +
                         [f"{v:<{w}}" for v, w in zip(rest, widths[1:])]).rstrip()

    body = [line(header)] + ([line(c) for c in cells] if cells else [empty])
    rule = "─" * max(len(l) for l in body)  # one solid rule to the end of the widest line
    return body[:1] + [rule] + body[1:]


def pick_index(line):
    text = (line or "").strip()
    if not text:
        return 1
    if len(text) == 1 and text.isdigit() and text != "0":
        return int(text)
    return None
