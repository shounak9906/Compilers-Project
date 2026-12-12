MODE="${1:-nll}"
cd "$(dirname "$0")"
ERR=$(mktemp)
fails=0

echo "=== borrow/nll: must be accepted with --borrowck $MODE (expected output checked)"
for f in borrow/nll/*.bx; do
  if python3 bxc.py --borrowck "$MODE" "$f" >/dev/null 2>"$ERR"; then
    if ./"${f%.bx}.exe" | diff -q - "${f%.bx}.expected" >/dev/null; then
      echo "  ok          $f"
    else
      echo "  BAD OUTPUT  $f"; fails=$((fails+1))
    fi
  else
    echo "  REJECTED    $f   $(head -1 "$ERR")"; fails=$((fails+1))
  fi
done

echo "=== borrow/reject: must be rejected"
for f in borrow/reject/*.bx; do
  if python3 bxc.py --borrowck "$MODE" --tac-only "$f" >/dev/null 2>"$ERR"; then
    echo "  ACCEPTED    $f"; fails=$((fails+1))
  else
    echo "  ok          $f   $(head -1 "$ERR")"
  fi
done

echo "=== examples: must be accepted"
n=0
for f in examples/*.bx; do
  n=$((n+1))
  if ! python3 bxc.py --borrowck "$MODE" --tac-only "$f" >/dev/null 2>"$ERR"; then
    echo "  REJECTED    $f   $(head -1 "$ERR")"; fails=$((fails+1))
  fi
done
echo "  $n examples checked"

# remove the files generated next to the tests
rm -f borrow/*/*.tac borrow/*/*.s borrow/*/*.exe examples/*.tac examples/*.s examples/*.exe
rm -f "$ERR"

echo
echo "$fails failure(s)"
[ "$fails" -eq 0 ]
