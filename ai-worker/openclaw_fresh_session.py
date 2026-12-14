#!/usr/bin/env python3
"""Optional adapter. One unique OpenClaw session key per invocation, no delivery.
Requires a compatible CLI/Gateway; explicitly set FINANCE_OPENCLAW_AGENT.
"""
import os
import subprocess
import sys
import uuid


def command(agent, session_key):
    return ['openclaw','agent','--agent',agent,'--session-key',session_key,'--message-file','-']


def main():
    agent=(sys.argv[1] if len(sys.argv)==2 else os.environ.get('FINANCE_OPENCLAW_AGENT','')).strip()
    if not agent:
        print('FINANCE_OPENCLAW_AGENT required',file=sys.stderr);return 2
    key='finance-'+uuid.uuid4().hex
    try:
        # Inherit standard input/output: plain response text expected by finance worker.
        return subprocess.run(command(agent,key),check=False).returncode
    except FileNotFoundError:
        print('openclaw CLI not found',file=sys.stderr);return 2

if __name__=='__main__':
    raise SystemExit(main())
