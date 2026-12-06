#!/bin/zsh
# Saves your Cloudinary API key and secret into .env (git-ignored). Run: zsh admin/set-cloudinary-keys.sh
cd "${0:A:h}/.." || exit 1
[ -f .env ] || cp .env.example .env
echo
echo "  Cloudinary → Settings → API Keys (the Root row)"
echo
while true; do
  printf '  1) Paste the API Key (the number), then Enter: '
  read -r k; k="${k//[[:space:]]/}"
  [[ "$k" =~ '^[0-9]{8,20}$' ]] && break
  echo "     That isn't the API key number. Try again."
done
while true; do
  printf '  2) Paste the API Secret (stays hidden), then Enter: '
  read -rs s; echo; s="${s//[[:space:]]/}"
  [[ "$s" =~ '^[A-Za-z0-9_-]{20,40}$' ]] && break
  echo "     That doesn't look like the secret. Copy it again with its copy icon."
done
sed -i '' -e "s|^CLOUDINARY_API_KEY=.*|CLOUDINARY_API_KEY=$k|" -e "s|^CLOUDINARY_API_SECRET=.*|CLOUDINARY_API_SECRET=$s|" .env
echo
echo "  ✓ Saved. You can close this tab."
