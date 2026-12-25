#!/bin/bash
# Needs: apt-get install dovecot-imapd. Runs a throwaway mail server and tests the program against it.
set -e
D=$(mktemp -d); chmod 755 "$D"; HERE=$(cd "$(dirname "$0")" && pwd)
id vmail >/dev/null 2>&1 || useradd -m vmail
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$D/key.pem" -out "$D/cert.pem" -days 30 -subj /CN=localhost -addext subjectAltName=DNS:localhost 2>/dev/null
cat > "$D/dovecot.conf" <<CONF
listen = *
protocols = imap
base_dir = $D/run
log_path = $D/log
ssl = required
ssl_cert = <$D/cert.pem
ssl_key = <$D/key.pem
mail_location = maildir:/home/vmail/${D##*/}/%u
mail_uid = vmail
mail_gid = vmail
first_valid_uid = 100
passdb {
  driver = static
  args = password=abcdefghijklmnop
}
userdb {
  driver = static
  args = uid=vmail gid=vmail home=/home/vmail/%u
}
service imap-login {
  inet_listener imap { 
    port = 0 
  }
  inet_listener imaps { 
    port = 9994 
    ssl = yes 
  }
}
namespace inbox {
  inbox = yes
  separator = /
  mailbox Trash { 
    auto = create 
    special_use = \\Trash 
  }
  mailbox Sent { 
    auto = create 
    special_use = \\Sent 
  }
  mailbox Bulk { 
    auto = create 
    special_use = \\Junk 
  }
}
CONF
dovecot -c "$D/dovecot.conf"
trap 'doveadm -c "$D/dovecot.conf" stop' EXIT
sleep 1
SSL_CERT_FILE="$D/cert.pem" YAHOO_CLEANUP_SERVER=localhost:9994 YAHOO_CLEANUP_DATA="$D/data" python3 "$HERE/mailbox_test.py"
