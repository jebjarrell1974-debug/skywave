#!/usr/bin/env bash
# Makes 12 short tagged test tones in ./music/{Power,Gold,Recurrent} so the station has something to play.
set -euo pipefail
cd "$(dirname "$0")/.."
i=0
for cat in Power Gold Recurrent; do
  mkdir -p "music/$cat"
  for n in 1 2 3 4; do
    i=$((i+1))
    docker compose run --rm --no-deps -v "$PWD/music:/out" --entrypoint ffmpeg app -loglevel error -y \
      -f lavfi -i "sine=frequency=$((200+i*40)):duration=25" -ac 2 -ar 44100 -b:a 128k \
      -metadata title="Test Song $i" -metadata artist="Test Artist $i" \
      "/out/$cat/Test Artist $i - Test Song $i.mp3"
  done
done
echo "Made 12 test songs in ./music"
