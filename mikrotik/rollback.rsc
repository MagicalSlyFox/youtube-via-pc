# ============================================================
# youtube-via-pc - MikroTik RouterOS 7 rollback
# ============================================================
# Upload and run:
#   /import file-name=rollback.rsc
#
# Removes only objects owned by this project:
#   NAT comment phone-youtube-sni-proxy
#   filter comments phone-youtube-block-quic and phone-block-ipv6
#   address-list yt
#   DNS static entries with comment user-youtube-doh
#
# The last block removes the DoH DNS records. Comment it out if you want
# to keep the youtube.com NXDOMAIN workaround.

/ip firewall nat remove [find comment="phone-youtube-sni-proxy"]
/ip firewall filter remove [find comment="phone-youtube-block-quic"]
/ipv6 firewall filter remove [find comment="phone-block-ipv6"]
# Remove static entries only; dynamic children are withdrawn by RouterOS.
/ip firewall address-list remove [find list="yt" dynamic=no]

/ip dns static remove [find comment="user-youtube-doh"]
/ip dns cache flush

:put "youtube-via-pc MikroTik rules removed"
