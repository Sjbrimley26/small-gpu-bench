#!/usr/bin/env bash
# Granite4.2 pass: solo extraction, then granite as auditor of every pass-1 seat (rerun after a failed first attempt).
set -u
cd "$(dirname "$0")/.."
D="${CALL_CHAIN_DIR:?set CALL_CHAIN_DIR to the call-chain-20261124 raw directory}"; P1="$D/p1"; C="$D/chain-granite"
scripts/call_sweep.sh "$P1" "granite42-3b:think"
B=bolt-agent-think; F=frog-agent-think; G=gemma4-agent-think; S=spark-think; N=granite42-3b
scripts/call_chain_sweep.sh "$P1" "$C" "$N:$B:reject $N:$F:reject $N:$G:reject $N:$S:reject $N:$N:reject $N:$B:quote"
