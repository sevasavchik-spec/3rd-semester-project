#!/bin/bash
cd "$(dirname "$0")" || exit 1

export API_KEY="2c65kGR8Muz68rUVcw0w"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Не найден python3. Установите Python 3 и запустите файл снова."
  read -r -p "Нажмите Enter для закрытия..."
  exit 1
fi

python3 server.py
status=$?
echo
if [ "$status" -ne 0 ]; then
  read -r -p "Нажмите Enter для закрытия..."
fi
exit "$status"
