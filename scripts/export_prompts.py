#!/usr/bin/env python3
"""Export this project's Claude Code conversations to markdown in prompts/.

Reads the session transcripts Claude Code keeps under ~/.claude/projects/ for this repo (the main checkout and
its .claude/worktrees/*), and writes one markdown file per conversation, numbered in the order they were started,
plus an index (prompts/README.md). Only the user's prompts and Claude's replies are kept: tool calls, tool output,
thinking, subagent traffic and automated notifications are left out.

The README also gets an estimated API cost per conversation (subagents included, at list prices), a one-line summary
and a category from prompts/sessions.json (hand-written, keyed by session id; add entries for new sessions), and a
timeline (prompts/timeline.svg) of when each conversation was busy. A conversation counts as busy while Claude is
generating or waiting on a tool, not while it waits for the user, and stretches when no conversation was busy are cut
out of the timeline.

The generated files are rewritten each run, so rerun it to pick up new conversations:

    python3 scripts/export_prompts.py --exclude <id-of-the-session-running-this>

A session forked from another (e.g. a "side chat") starts with a copy of its parent's history; those copied records
are skipped, and a session with no prompts of its own is left out.
"""
import argparse
import glob
import json
import os
import re
import subprocess
from datetime import datetime
from xml.sax.saxutils import escape

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# $ per million tokens: input, output, cache read. Cache writes are 1.25x input (5 min) or 2x input (1 h).
PRICES = {'claude-opus-5-5': (4, 20, .2), 'claude-sonnet-5-5': (2, 10, .1), 'claude-fable-5-2': (8, 40, .2)}
CATEGORIES = {  # name: colour
    'set up': '#8b5cf6', 'bug fix': '#e5484d', 'enhancement': '#2f9e44',
    'performance': '#f08c00', 'infrastructure': '#1c7ed6', 'uncategorised': '#868e96'}
IDLE_GAP = 60  # seconds; a longer gap that ends in anything but model output or a tool result is idle time


def project_dirs():
    """Claude Code's transcript folders for the main checkout and its worktrees."""
    common = subprocess.check_output(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                                     cwd=REPO, text=True).strip()
    key = re.sub(r'[^A-Za-z0-9]', '-', os.path.dirname(common))
    base = os.path.expanduser('~/.claude/projects')
    return [os.path.join(base, key)] + glob.glob(os.path.join(base, glob.escape(key) + '--claude-worktrees-*'))


def clean(text):
    return re.sub(r'<system-reminder>.*?</system-reminder>', '', text, flags=re.S).strip()


def relink(text):
    """Replies link repo files relative to the repo root; make those links work from prompts/."""
    return re.sub(r'\]\((?!https?:|#|/|mailto:)([^)\s]+)\)', r'](../\1)', text)


def usage(path, sid):
    """Estimated $ cost, total tokens and busy intervals for a session, its subagents included."""
    files = [path] + glob.glob(os.path.join(os.path.dirname(path), sid, 'subagents', '*.jsonl'))
    messages, intervals = {}, []
    for fpath in files:
        last = None
        with open(fpath) as f:
            for line in f:
                d = json.loads(line)
                if d.get('sessionId') not in (None, sid) or d.get('type') not in ('user', 'assistant'):
                    continue
                m = d['message']
                if d['type'] == 'assistant' and m.get('usage') and m.get('id'):
                    messages[m['id']] = (m.get('model'), m['usage'])  # one message is logged once per content block
                t = datetime.fromisoformat(d['timestamp'].replace('Z', '+00:00')).timestamp()
                working = d['type'] == 'assistant' or (
                    isinstance(m['content'], list) and any(x.get('type') == 'tool_result' for x in m['content']))
                if last is not None and (working or t - last < IDLE_GAP):
                    intervals.append((last, t))
                last = t
    cost = tokens = 0
    for model, u in messages.values():
        price_in, price_out, price_read = PRICES.get(model, PRICES['claude-opus-5-5'])
        cc = u.get('cache_creation') or {}
        write_1h = cc.get('ephemeral_1h_input_tokens', 0)
        write_5m = cc.get('ephemeral_5m_input_tokens', 0) if cc else u.get('cache_creation_input_tokens', 0)
        fresh, out, read = u.get('input_tokens', 0), u.get('output_tokens', 0), u.get('cache_read_input_tokens', 0)
        tokens += fresh + out + read + write_1h + write_5m
        cost += (fresh * price_in + write_1h * price_in * 2 + write_5m * price_in * 1.25
                 + read * price_read + out * price_out) / 1e6
    return cost, tokens, merge(intervals)


def merge(intervals):
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def timeline_svg(rows):
    """rows: (number, title, category, busy intervals). Time when nothing was busy is cut out."""
    active = merge([iv for *_, ivs in rows for iv in ivs])
    total = sum(b - a for a, b in active)
    label_w, plot_w, row_h, top = 230, 640, 14, 46
    width, height = label_w + plot_w + 10, top + row_h * len(rows) + 46

    def x(t):
        done = 0
        for a, b in active:
            if t <= b:
                return label_w + (done + max(0, t - a)) / total * plot_w
            done += b - a
        return label_w + plot_w

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
           'font-family="-apple-system, Segoe UI, Helvetica, Arial, sans-serif" font-size="11">',
           '<style>text{fill:#1f2328}.muted{fill:#656d76}.grid{stroke:#d0d7de}.band{fill:#f6f8fa}'
           '@media (prefers-color-scheme: dark){text{fill:#e6edf3}.muted{fill:#9198a1}.grid{stroke:#3d444d}'
           '.band{fill:#151b23}}</style>',
           f'<text x="{label_w}" y="14" font-weight="600">Busy time only: {total / 3600:.1f} h, with idle '
           f'stretches cut out</text>']
    # Dashed lines where idle stretches of 30+ minutes were cut out, labelled with the clock time work resumed;
    # the longest breaks get labels first so day changes are never crowded out.
    breaks = [(float('inf'), active[0][0])] + [
        (a - active[i - 1][1], a) for i, (a, _) in enumerate(active) if i and a - active[i - 1][1] >= 1800]
    labelled = []
    for gap, a in sorted(breaks, reverse=True):
        px = x(a)
        out.append(f'<line class="grid" x1="{px:.1f}" x2="{px:.1f}" y1="{top - 6}" y2="{top + row_h * len(rows)}" '
                   'stroke-dasharray="2 3"/>')
        if all(abs(px - other) > 62 for other in labelled):
            fmt = '%b %-d %H:%M' if gap > 6 * 3600 else '%H:%M'
            out.append(f'<text class="muted" x="{px + 2:.1f}" y="{top - 9}">'
                       f'{datetime.fromtimestamp(a).astimezone().strftime(fmt)}</text>')
            labelled.append(px)
    for i, (num, title, cat, ivs) in enumerate(rows):
        y = top + i * row_h
        if i % 2:
            out.append(f'<rect class="band" x="0" y="{y}" width="{width}" height="{row_h}"/>')
        short = title if len(title) <= 34 else title[:33] + '…'
        out.append(f'<text x="4" y="{y + 10.5}"><tspan class="muted">{num:02d}</tspan> {escape(short)}</text>')
        colour = CATEGORIES.get(cat, CATEGORIES['uncategorised'])
        for a, b in ivs:
            x0, x1 = x(a), x(b)
            out.append(f'<rect x="{x0:.1f}" y="{y + 2}" width="{max(x1 - x0, 2):.1f}" height="{row_h - 4}" '
                       f'rx="1.5" fill="{colour}"><title>{num:02d} {escape(title)}</title></rect>')
    y = top + row_h * len(rows) + 22
    lx = label_w
    for cat, colour in CATEGORIES.items():
        if cat == 'uncategorised' and not any(r[2] == cat for r in rows):
            continue
        out.append(f'<rect x="{lx}" y="{y - 9}" width="10" height="10" rx="2" fill="{colour}"/>'
                   f'<text x="{lx + 14}" y="{y}">{cat}</text>')
        lx += 24 + 6.5 * len(cat)
    out.append('</svg>')
    return '\n'.join(out) + '\n'


def read_session(path):
    sid = os.path.basename(path)[:-len('.jsonl')]
    title, start, turns = None, None, []
    with open(path) as f:
        for line in f:
            d = json.loads(line)
            if d.get('sessionId') not in (None, sid):
                continue  # history copied from the session this one was forked from
            t = d.get('type')
            if t == 'custom-title' and d.get('customTitle'):
                title = d['customTitle']
            elif t == 'attachment':
                a = d['attachment']
                # A prompt the user sent while Claude was mid-turn.
                if a.get('type') == 'queued_command' and (a.get('origin') or {}).get('kind') == 'human':
                    text = clean(a['prompt'])
                    if text:
                        start = start or d['timestamp']
                        turns.append(('user', text + '\n\n*(sent while Claude was working)*'))
            elif t == 'user' and not d.get('isSidechain'):
                if (d.get('origin') or {}).get('kind') != 'human':
                    continue  # tool results, notifications, injected context
                content = d['message']['content']
                parts = [content] if isinstance(content, str) else [
                    x['text'] if x.get('type') == 'text' else '*[image]*'
                    for x in content if x.get('type') in ('text', 'image')]
                text = clean('\n\n'.join(parts))
                if text:
                    start = start or d['timestamp']
                    turns.append(('user', text))
            elif t == 'assistant' and not d.get('isSidechain'):
                content = d['message']['content']
                for x in content if isinstance(content, list) else []:
                    if x.get('type') == 'text' and x['text'].strip():
                        turns.append(('assistant', relink(x['text'].strip())))
    if not any(role == 'user' for role, _ in turns):
        return None
    return start, sid, title or turns[0][1].splitlines()[0][:60], turns, usage(path, sid)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--out', default=os.path.join(REPO, 'prompts'), help='output folder (default: prompts/)')
    ap.add_argument('--exclude', nargs='*', default=[], metavar='SESSION_ID',
                    help='session ids to leave out, e.g. the one running this script')
    args = ap.parse_args()

    sessions = sorted(filter(None, (
        read_session(p) for d in project_dirs() for p in glob.glob(os.path.join(d, '*.jsonl'))
        if os.path.basename(p)[:-len('.jsonl')] not in args.exclude)))

    os.makedirs(args.out, exist_ok=True)
    for old in glob.glob(os.path.join(args.out, '[0-9]*.md')):
        os.remove(old)
    try:
        with open(os.path.join(args.out, 'sessions.json')) as f:
            meta = json.load(f)
    except FileNotFoundError:
        meta = {}
    rows, bars, total_cost, total_tokens = [], [], 0, 0
    for i, (start, sid, title, turns, (cost, tokens, busy)) in enumerate(sessions, 1):
        slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:50].strip('-')
        name = f'{i:02d}-{slug}.md'
        when = datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone().strftime('%Y-%m-%d %H:%M')
        lines = [f'# {i:02d}. {title}', '', f'*Started {when} · session `{sid}`*', '']
        for role, text in turns:
            lines += ['---', '', '## 🧑 Prompt' if role == 'user' else '### 🤖 Claude', '', text, '']
        with open(os.path.join(args.out, name), 'w') as f:
            f.write('\n'.join(lines))
        m = meta.get(sid, {})
        cat = m.get('category', 'uncategorised')
        prompts = sum(r == 'user' for r, _ in turns)
        rows.append(f'| {i} | [{title}]({name}) | {m.get("summary", "")} | {cat} | {when} | {prompts} | '
                    f'{tokens / 1e6:.1f}M | ${cost:,.2f} |')
        bars.append((i, title, cat, busy))
        total_cost += cost
        total_tokens += tokens
    with open(os.path.join(args.out, 'timeline.svg'), 'w') as f:
        f.write(timeline_svg(bars))

    index = ['# Prompts', '',
             'Every Claude Code conversation that built this project, in the order they were started. Each file keeps '
             "only the prompts and Claude's replies; tool calls, tool output and thinking are omitted.", '',
             'Regenerate with `python3 scripts/export_prompts.py` (see the script for details).', '',
             '## Timeline', '',
             'When each conversation was busy (Claude working, not waiting for a prompt). Stretches when no '
             'conversation was busy are cut out; dashed lines mark breaks of 10 minutes or more.', '',
             '![Timeline of conversations, coloured by category](timeline.svg)', '',
             '## Conversations', '',
             'Tokens and cost include subagents. Cost is an estimate at Anthropic API list prices for the models used '
             '(cache reads and writes priced as such), not what a subscription actually charged.', '',
             '| # | Conversation | What | Category | Started | Prompts | Tokens | Est. cost |',
             '|---|---|---|---|---|---|---|---|', *rows,
             f'| | **Total** | | | | | **{total_tokens / 1e6:.0f}M** | **${total_cost:,.2f}** |']
    with open(os.path.join(args.out, 'README.md'), 'w') as f:
        f.write('\n'.join(index) + '\n')
    print(f'Wrote {len(rows)} conversations to {args.out}')


if __name__ == '__main__':
    main()
