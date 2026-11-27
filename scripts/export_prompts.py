#!/usr/bin/env python3
"""Export this project's Claude Code conversations to markdown in prompts/.

Reads the session transcripts Claude Code keeps under ~/.claude/projects/ for this repo (the main checkout and
its .claude/worktrees/*), and writes one markdown file per conversation, numbered in the order they were started,
plus an index (prompts/README.md). Only the user's prompts and Claude's replies are kept: tool calls, tool output,
thinking, subagent traffic and automated notifications are left out.

The output is regenerated from scratch each run, so rerun it to pick up new conversations:

    python3 scripts/export_prompts.py --exclude <id-of-the-session-running-this>

A session forked from another (e.g. a "side chat") starts with a copy of its parent's history; those copied records
are skipped, and a session with no prompts of its own is left out.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
    return start, sid, title or turns[0][1].splitlines()[0][:60], turns


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--out', default=os.path.join(REPO, 'prompts'), help='output folder (default: prompts/)')
    ap.add_argument('--exclude', nargs='*', default=[], metavar='SESSION_ID',
                    help='session ids to leave out, e.g. the one running this script')
    args = ap.parse_args()

    sessions = sorted(filter(None, (
        read_session(p) for d in project_dirs() for p in glob.glob(os.path.join(d, '*.jsonl'))
        if os.path.basename(p)[:-len('.jsonl')] not in args.exclude)))

    shutil.rmtree(args.out, ignore_errors=True)
    os.makedirs(args.out)
    rows = []
    for i, (start, sid, title, turns) in enumerate(sessions, 1):
        slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:50].strip('-')
        name = f'{i:02d}-{slug}.md'
        when = datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone().strftime('%Y-%m-%d %H:%M')
        lines = [f'# {i:02d}. {title}', '', f'*Started {when} · session `{sid}`*', '']
        for role, text in turns:
            lines += ['---', '', '## 🧑 Prompt' if role == 'user' else '### 🤖 Claude', '', text, '']
        with open(os.path.join(args.out, name), 'w') as f:
            f.write('\n'.join(lines))
        rows.append(f'| {i} | [{title}]({name}) | {when} | {sum(r == "user" for r, _ in turns)} |')

    index = ['# Prompts', '',
             'Every Claude Code conversation that built this project, in the order they were started. Each file keeps '
             "only the prompts and Claude's replies; tool calls, tool output and thinking are omitted.", '',
             'Regenerate with `python3 scripts/export_prompts.py` (see the script for details).', '',
             '| # | Conversation | Started | Prompts |', '|---|---|---|---|', *rows]
    with open(os.path.join(args.out, 'README.md'), 'w') as f:
        f.write('\n'.join(index) + '\n')
    print(f'Wrote {len(rows)} conversations to {args.out}')


if __name__ == '__main__':
    main()
