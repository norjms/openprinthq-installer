cd /var/www/html && test -f wp-config.php && php -r '$m = @new mysqli(getenv("WORDPRESS_DB_HOST"),
  getenv("WORDPRESS_DB_USER"), getenv("WORDPRESS_DB_PASSWORD"), getenv("WORDPRESS_DB_NAME"));
  exit($m->connect_errno ? 1 : 0);'
