#!/data/data/com.termux/files/usr/bin/bash
# Termux'ta tek komutla başlat: bash ~/yt/start.sh
cd ~/yt && git pull -q
pkill -f "python app.py" 2>/dev/null; pkill cloudflared 2>/dev/null
export API_KEY="${API_KEY:-Kx7mQ2vR9tLp4Zn8Wb3A}"
termux-wake-lock
python app.py > ~/app.log 2>&1 &
sleep 3
echo "Adres (programa bunu yaz, sonuna / koy):"
cloudflared tunnel --url http://localhost:8000 2>&1 | grep --line-buffered -o "https://[a-z0-9-]*\.trycloudflare\.com"
