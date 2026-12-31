set -eu
cd /var/www/html
test -f wp-config.php
wp core is-installed 2>/dev/null || wp core install --url="$AHI_URL" --title="$AHI_TITLE" \
  --admin_user="$AHI_ADMIN_USER" --admin_password="$AHI_ADMIN_PASSWORD" --admin_email="${AHI_ADMIN_EMAIL:-$AHI_EMAIL}" \
  --skip-email
# The person's own password, while the installer still has it: their login is the store's administrator.
if [ -n "${AHI_OWNER_PASSWORD:-}" ]; then
  wp user update "$AHI_ADMIN_USER" --user_pass="$AHI_OWNER_PASSWORD" --skip-email > /dev/null
fi
OLD_URL="$(wp option get home 2>/dev/null || true)"
if [ -n "$OLD_URL" ] && [ "$OLD_URL" != "$AHI_URL" ]; then
  wp search-replace "$OLD_URL" "$AHI_URL" --skip-columns=guid --all-tables-with-prefix >/dev/null
fi
wp option update home "$AHI_URL" >/dev/null
wp option update siteurl "$AHI_URL" >/dev/null
wp plugin is-installed woocommerce || wp plugin install woocommerce --version="$AHI_WOO_VERSION"
wp plugin is-active woocommerce || wp plugin activate woocommerce
wp option update woocommerce_default_country "$AHI_COUNTRY" >/dev/null
wp option update woocommerce_currency "$AHI_CURRENCY" >/dev/null
wp option update woocommerce_weight_unit "$AHI_WEIGHT_UNIT" >/dev/null
wp option update woocommerce_dimension_unit "$AHI_DIMENSION_UNIT" >/dev/null
wp option update woocommerce_calc_taxes "$AHI_TAXES" >/dev/null
wp option update woocommerce_email_from_address "$AHI_EMAIL" >/dev/null
wp option update permalink_structure '/%postname%/' >/dev/null
test -f .htaccess || printf '%s' "$AHI_HTACCESS" > .htaccess
if ! grep -q upload_max_filesize .htaccess; then
  { printf '%s\n' "$AHI_UPLOADS"; cat .htaccess; } > .htaccess.new
  cat .htaccess.new > .htaccess
  rm .htaccess.new
fi
wp rewrite flush >/dev/null
mkdir -p wp-content/mu-plugins
printf '%s' "$AHI_CONNECTOR" > wp-content/mu-plugins/__CONNECTOR__
printf '%s' "$AHI_MAIL_PLUGIN" > wp-content/mu-plugins/__MAIL__
# B36: the administrator signs in with their OpenPrintHQ login; this is the account that does.
printf '%s' "$AHI_SSO_PLUGIN" > wp-content/mu-plugins/__SSO__
printf '%s' "$AHI_QUOTES_PLUGIN" > wp-content/mu-plugins/__QUOTES__
wp option update artisanhub_sso_admin "$AHI_ADMIN_USER" >/dev/null
if [ -n "${AHI_CA:-}" ]; then
  { cat wp-includes/certificates/ca-bundle.crt; printf '\n%s\n' "$AHI_CA"; } > wp-content/__CA_BUNDLE__
else
  rm -f wp-content/__CA_BUNDLE__
fi
wp option update artisan_hub_api_key "$AHI_HUB_KEY" >/dev/null
wp eval "$AHI_KEYS_PHP"
echo "AHI-PLUGINS $(wp plugin list --field=name --format=csv | tail -n +1 | tr '\n' ',')"
echo AHI-SETUP-DONE
