# Run via stdin inside the approved MySQL verifier. Output is private table inventory.
set +x
set -euo pipefail
expected=${1:?source UUID required}
[[ $expected =~ ^[0-9a-fA-F-]{36}$ ]]
client=(mysql --no-defaults --protocol=SOCKET --socket=/tmp/verify.sock -BN --raw)
root_sql() { MYSQL_PWD="$MYSQL_ROOT_PASSWORD" "${client[@]}" -uroot -e "$1"; }
for file in /proc/net/tcp /proc/net/tcp6; do
  [[ -r $file ]]
  while read -r index local remote state rest; do [[ $state != 0A ]] || exit 1; done <"$file"
done
identity=$(root_sql "SELECT @@server_uuid, VERSION(), @@skip_networking, @@event_scheduler, @@super_read_only,
 @@innodb_flush_log_at_trx_commit, @@sync_binlog, @@log_bin, @@innodb_doublewrite,
 (SELECT COUNT(*) FROM information_schema.plugins WHERE plugin_name='mysqlx' AND plugin_status='ACTIVE'),
 (SELECT COUNT(*) FROM performance_schema.replication_connection_status WHERE SERVICE_STATE='ON'),
 (SELECT COUNT(*) FROM performance_schema.replication_applier_status WHERE SERVICE_STATE='ON')")
[[ $identity == "$expected"$'\t8.0.46\t1\tDISABLED\t1\t1\t1\t1\tON\t0\t0\t0' ]]
[[ -n $MYSQL_USER && $MYSQL_USER != root && -n $MYSQL_PASSWORD ]]
for db in acore_auth acore_characters acore_playerbots acore_world; do
  query="SELECT TABLE_NAME FROM information_schema.tables WHERE TABLE_SCHEMA='$db' AND TABLE_TYPE='BASE TABLE' ORDER BY BINARY TABLE_NAME"
  tables=$(root_sql "$query")
  [[ -n $tables ]]
  app=$(MYSQL_PWD="$MYSQL_PASSWORD" "${client[@]}" -u"$MYSQL_USER" -D "$db" \
    -e "SELECT SUBSTRING_INDEX(CURRENT_USER(),'@',1),DATABASE()")
  [[ $app == "$MYSQL_USER"$'\t'"$db" ]]
  first=${tables%%$'\n'*}
  [[ $first =~ ^[a-zA-Z0-9_$]+$ ]]
  MYSQL_PWD="$MYSQL_PASSWORD" "${client[@]}" -u"$MYSQL_USER" -D "$db" \
    -e "SELECT 1 FROM \`$first\` LIMIT 1" >/dev/null
  while IFS= read -r name; do
    [[ $name =~ ^[a-zA-Z0-9_$]+$ ]]
    result=$(root_sql "CHECK TABLE \`$db\`.\`$name\`")
    [[ $result == "$db.$name"$'\tcheck\tstatus\tOK' ]]
    printf '%s.%s\n' "$db" "$name"
  done <<< "$tables"
  after=$(root_sql "$query")
  [[ $after == "$tables" ]]
done
