#!/usr/bin/env bash
# Generator settings of every shipped world set (CPU only; the full label pass takes hours with --workers 16).
# Writes to work/sets/<set> (MT_OUT) so the shipped data/sets/<set> is never overwritten; compare the outputs with
# data/sets/<set> (worlds and labels are deterministic given the seeds). Remove MT_OUT to write into data/sets.
#   bash scripts/build_benchmark.sh [SET ...]      # default: the two Core sets
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH=$PWD PYTHONHASHSEED=0 MT_CHECK_S=300
B="python -m grayagent.benchmark.build"
W=${WORKERS:-16}
run(){ local set=$1; shift
  ( export MT_SET=$set MT_OUT=${OUT_ROOT:-work/sets}/$set "$@"
    $B scenes && $B bind && nice -n 15 $B label --workers $W --tag all && $B items ) ; }
NEW=PS,MN,RT,AC,RS,CB,CA,PO,IR,G1,G3
for s in ${@:-bv1_U fz1_U825}; do case $s in
  # Core Benchmark worlds (8 held-out scenarios; 80 s windows)
  bv1_U)    run bv1_U    MT_SEEDS="T05:190100,190101,190103,190104;OSM_BackBay:190100,190101,190102,190103" MT_FAMS=$NEW,DJ,DU,OR MT_LABEL_DURS=80 ;;
  fz1_U825) run fz1_U825 MT_SEED0=190100 MT_NSEEDS=4 MT_FAMS=RC,YX,IV,SQ,AT,FS MT_LEVEL=0.825 MT_LABEL_DURS=80 ;;
  # development / training worlds (strategy selection, policy search, oracle diagnosis); fz1_S labels are shipped as
  # items_v11.json (relabelled with a 300 s per-check cap)
  bv1_S)    run bv1_S    MT_SEEDS="T05:190000,190002,190003;OSM_BackBay:190000,190001,190002" MT_FAMS=$NEW,SQ,IV,FS ;;
  fz1_S)    run fz1_S    MT_SEED0=190000 MT_NSEEDS=3 MT_FAMS=RC,YX,DJ,AT,DU,OR MT_ITEMS_SUFFIX=_v11 ;;
  # learning worlds (L induction)
  bv1L_S)   run bv1L_S   MT_SEED0=195000 MT_NSEEDS=2 MT_LABEL_DURS=80 MT_FAMS=PS,AT,SQ,IV,OR,FS,PO,RC,YX,DJ,DU,RT,AC,RS,CB,CA,IR,G1,G3 ;;
  bv1L_I)   run bv1L_I   MT_SEEDS="T05:195500,195503;OSM_BackBay:195503,195632" MT_FAMS=MC,MP,MA,MW,M3 MT_BIND_T=300 MT_LABEL_DURS=300 ;;
  # Capability Extension worlds, then the pre-registered test rule (EXTENSION_TEST_RULE.md)
  v11test_R) python -m grayagent.benchmark.ext.gen_test_pool --out ${OUT_ROOT:-work/sets}/v11test_R
             python -m grayagent.benchmark.ext.make_test11 build ${OUT_ROOT:-work/sets}/v11test_R --workers $W ;;
  *) echo "unknown set $s"; exit 2 ;;
esac; done
# Evidence classes and the Core manifest (read data/sets and data/labels; outputs in work/regenerated):
#   BV1_EV_SPLIT=test python -m grayagent.benchmark.evcond; BV1_EV_SPLIT=test python -m grayagent.benchmark.evcond_c
#   BV1_EV_SPLIT=test python -m grayagent.benchmark.evcond_mp; python -m grayagent.benchmark.make_test_manifest
