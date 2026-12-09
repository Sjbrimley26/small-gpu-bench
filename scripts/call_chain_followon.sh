#!/usr/bin/env bash
# Follow-on to the CALL-SYN pass-1 sweep: wait for it, run granite4.2 solo (same P1 dir), then every chain arm.
set -u
cd "$(dirname "$0")/.."
D="${CALL_CHAIN_DIR:?set CALL_CHAIN_DIR to the call-chain-20261124 raw directory}"; P1="$D/p1"; C="$D/chain"
until grep -q "^ALL DONE" "$P1/progress.log" 2>/dev/null; do sleep 30; done
scripts/call_sweep.sh "$P1" "granite42-3b:think"
B=bolt-agent-think; F=frog-agent-think; G=gemma4-agent-think; S=spark-think; N=granite42-3b
scripts/call_chain_sweep.sh "$P1" "$C" "\
$F:$B:reject $F:$G:reject $F:$S:reject $F:$F:reject $F:$N:reject $F:$B:quote \
$B:$F:reject $B:$B:reject \
$N:$B:reject $N:$F:reject $N:$G:reject $N:$S:reject $N:$N:reject $N:$B:quote"
