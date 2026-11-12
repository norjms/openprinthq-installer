# The store's check from outside (reach.store, V2-STORE-12), one action per run, chosen by AHI_DO. ``new`` puts
# in place the mu-plugin that answers the check and keeps a one-time code until AHI_EXPIRES (Unix seconds);
# ``seen`` prints the code the store last received from outside, and how it came. Runs as WordPress's own user.
set -e
cd /var/www/html

case "$AHI_DO" in
new)
  mkdir -p wp-content/mu-plugins
  printf '%s' "$AHI_REACH_PLUGIN" > wp-content/mu-plugins/artisanhub-reach.php
  wp option update ahi_reach_token "$AHI_TOKEN" --autoload=no > /dev/null
  wp option update ahi_reach_expires "$AHI_EXPIRES" --autoload=no > /dev/null
  wp option delete ahi_reach_seen > /dev/null 2>&1 || true
  echo "AHI-REACH-NEW"
  ;;
seen)
  echo "AHI-REACH-SEEN $(wp option get ahi_reach_seen 2> /dev/null || true)"
  ;;
esac
