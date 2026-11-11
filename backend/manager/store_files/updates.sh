# The store's updates (V2-UPD-01, V2-UPD-02), one action per run, chosen by AHI_DO. Runs as WordPress's own user
# in WP-CLI's container, with WordPress's files at /var/www/html and the snapshots volume at /snapshots.
# Prints AHI- lines the manager reads; anything else is for the log.
set -e
cd /var/www/html

case "$AHI_DO" in
check)
  echo "AHI-CORE $(wp core version)"
  wp core check-update --format=csv --fields=version,update_type 2>/dev/null | tail -n +2 \
    | sed 's/^/AHI-CORE-UPDATE /' || true
  wp plugin list --fields=name,version,update_version --format=csv | tail -n +2 \
    | grep -E "^($AHI_PLUGINS)," | sed 's/^/AHI-PLUGIN /' || true
  ;;
snapshot)
  mkdir -p "/snapshots/$AHI_SNAP"
  wp db export "/snapshots/$AHI_SNAP/db.sql" --skip-ssl --quiet
  tar -cf "/snapshots/$AHI_SNAP/html.tar" -C /var/www/html .
  # Only the newest snapshots are kept.
  ls -1 /snapshots | sort -r | tail -n "+$((AHI_KEEP + 1))" | while read -r old; do rm -rf "/snapshots/$old"; done
  echo "AHI-SNAPSHOT $AHI_SNAP"
  ;;
update)
  if [ -n "$AHI_CORE_TO" ]; then
    wp core update --version="$AHI_CORE_TO"
    wp core update-db
  fi
  for item in $AHI_PLUGIN_TO; do
    wp plugin update "${item%%=*}" --version="${item#*=}"
  done
  wp wc update 2>/dev/null || true
  wp core is-installed
  for item in $AHI_PLUGIN_TO; do wp plugin is-active "${item%%=*}"; done
  echo "AHI-HOME $(wp eval 'echo wp_remote_retrieve_response_code(wp_remote_get(home_url("/"), array("sslverify" => false, "timeout" => 30)));')"
  echo "AHI-UPDATED"
  ;;
rollback)
  test -f "/snapshots/$AHI_SNAP/db.sql"
  find /var/www/html -mindepth 1 -delete
  tar -xf "/snapshots/$AHI_SNAP/html.tar" -C /var/www/html
  wp db import "/snapshots/$AHI_SNAP/db.sql" --skip-ssl
  echo "AHI-ROLLED-BACK $AHI_SNAP"
  ;;
esac
