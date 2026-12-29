# ============================================================
# youtube-via-pc - MikroTik RouterOS 7 setup
# ============================================================
# Run in a WinBox terminal after uploading this file to the router:
#   /import file-name=setup.rsc
#
# The variable values below and the GGC range are fictional examples.
# Change them to your real addresses before importing.
# The script is idempotent: it removes and re-adds only the rules, address
# list and DNS records owned by this project (identified by comments/list).
# The src-address of the three rules can later be changed from the web
# dashboard ("Client range") without re-importing this file.

# Client range: every WireGuard client in this IPv4 subnet is intercepted.
# A single client can be written as /32. Set the real IPv6 ULA prefix for
# the clients; if you do not want the IPv6 reject rule, comment out its line.
:local ytClient4 "10.88.63.0/24"
:local ytClient6 "fd42:6b1d:9e57::/64"
:local ytPc4 "10.77.31.24"
:local ytProxyPort "8443"
:local ytList "yt"
:local ytNatComment "phone-youtube-sni-proxy"
:local ytQuicComment "phone-youtube-block-quic"
:local ytIpv6Comment "phone-block-ipv6"
:local ytDnsComment "user-youtube-doh"

# --- remove previous project rules (no-op on a clean router) ---
/ip firewall nat remove [find comment=$ytNatComment]
/ip firewall filter remove [find comment=$ytQuicComment]
/ipv6 firewall filter remove [find comment=$ytIpv6Comment]

# --- address list: domains resolved by RouterOS into dynamic IPv4 entries ---
# Remove only static entries; dynamic children are withdrawn by RouterOS.
/ip firewall address-list remove [find list=$ytList dynamic=no]

# Core YouTube / Google names (21)
/ip firewall address-list add list=$ytList address=youtube.com comment=yt-dns
/ip firewall address-list add list=$ytList address=www.youtube.com comment=yt-dns
/ip firewall address-list add list=$ytList address=m.youtube.com comment=yt-dns
/ip firewall address-list add list=$ytList address=youtu.be comment=yt-dns
/ip firewall address-list add list=$ytList address=googlevideo.com comment=yt-dns
/ip firewall address-list add list=$ytList address=www.googlevideo.com comment=yt-dns
/ip firewall address-list add list=$ytList address=ytimg.com comment=yt-dns
/ip firewall address-list add list=$ytList address=i.ytimg.com comment=yt-dns
/ip firewall address-list add list=$ytList address=yt3.ggpht.com comment=yt-dns
/ip firewall address-list add list=$ytList address=yt4.ggpht.com comment=yt-dns
/ip firewall address-list add list=$ytList address=yt3.googleusercontent.com comment=yt-dns
/ip firewall address-list add list=$ytList address=youtube-nocookie.com comment=yt-dns
/ip firewall address-list add list=$ytList address=youtubekids.com comment=yt-dns
/ip firewall address-list add list=$ytList address=youtube.googleapis.com comment=yt-dns
/ip firewall address-list add list=$ytList address=youtubei.googleapis.com comment=yt-dns
/ip firewall address-list add list=$ytList address=youtubeembeddedplayer.googleapis.com comment=yt-dns
/ip firewall address-list add list=$ytList address=youtube-ui.l.google.com comment=yt-dns
/ip firewall address-list add list=$ytList address=wide-youtube.l.google.com comment=yt-dns
/ip firewall address-list add list=$ytList address=yt-video-upload.l.google.com comment=yt-dns
/ip firewall address-list add list=$ytList address=ytimg.l.google.com comment=yt-dns
/ip firewall address-list add list=$ytList address=jnn-pa.googleapis.com comment=yt-dns

# Additional Google services used by the Android app (10)
/ip firewall address-list add list=$ytList address=play.googleapis.com comment=yt-extra
/ip firewall address-list add list=$ytList address=accounts.google.com comment=yt-extra
/ip firewall address-list add list=$ytList address=www.googleapis.com comment=yt-extra
/ip firewall address-list add list=$ytList address=ssl.gstatic.com comment=yt-extra
/ip firewall address-list add list=$ytList address=lh3.googleusercontent.com comment=yt-extra
/ip firewall address-list add list=$ytList address=consent.youtube.com comment=yt-extra
/ip firewall address-list add list=$ytList address=ads.youtube.com comment=yt-extra
/ip firewall address-list add list=$ytList address=www.google.com comment=yt-extra
/ip firewall address-list add list=$ytList address=googleads.g.doubleclick.net comment=yt-extra
/ip firewall address-list add list=$ytList address=www.googletagmanager.com comment=yt-extra

# Explicit IPs observed for play.googleapis.com (3)
/ip firewall address-list add list=$ytList address=64.233.164.198 comment=yt-extra-ip
/ip firewall address-list add list=$ytList address=64.233.165.198 comment=yt-extra-ip
/ip firewall address-list add list=$ytList address=108.177.96.198 comment=yt-extra-ip

# Google IPv4 ranges (8) - cover googlevideo edges that the domains do not
/ip firewall address-list add list=$ytList address=74.125.0.0/16 comment=yt-google-cidr
/ip firewall address-list add list=$ytList address=64.233.160.0/19 comment=yt-google-cidr
/ip firewall address-list add list=$ytList address=108.177.0.0/17 comment=yt-google-cidr
/ip firewall address-list add list=$ytList address=142.250.0.0/15 comment=yt-google-cidr
/ip firewall address-list add list=$ytList address=172.217.0.0/16 comment=yt-google-cidr
/ip firewall address-list add list=$ytList address=173.194.0.0/16 comment=yt-google-cidr
/ip firewall address-list add list=$ytList address=209.85.128.0/17 comment=yt-google-cidr
/ip firewall address-list add list=$ytList address=216.58.192.0/19 comment=yt-google-cidr

# Local Google Global Cache prefix (1): 203.0.113.0/24 is a PLACEHOLDER.
# Replace it with the /24 your rrN---sn-<cluster>.googlevideo.com names resolve to.
/ip firewall address-list add list=$ytList address=203.0.113.0/24 comment=yt-google-cache

# --- TCP 443 from the client range to the PC SNI proxy ---
/ip firewall nat add chain=dstnat action=dst-nat to-addresses=$ytPc4 to-ports=$ytProxyPort protocol=tcp src-address=$ytClient4 dst-address-list=$ytList dst-port=443 comment=$ytNatComment place-before=0

# --- reject QUIC so the client falls back to TCP ---
/ip firewall filter add chain=forward action=reject reject-with=icmp-port-unreachable protocol=udp src-address=$ytClient4 dst-address-list=$ytList dst-port=443 comment=$ytQuicComment place-before=0

# --- reject the clients' IPv6 beyond the tunnel (avoids 10s timeouts) ---
/ipv6 firewall filter add chain=forward action=reject reject-with=icmp-admin-prohibited src-address=$ytClient6 comment=$ytIpv6Comment place-before=0

# --- static A records for youtube.com / www / m (obtained via DoH) ---
# Apex youtube.com returns NXDOMAIN through the ISP's DNS; these entries fix it.
# Refresh these IPs occasionally; comment out this block if your DNS is clean.
/ip dns static remove [find comment=$ytDnsComment]

/ip dns static add name=youtube.com address=142.251.150.4 comment=$ytDnsComment
/ip dns static add name=youtube.com address=142.251.151.4 comment=$ytDnsComment
/ip dns static add name=youtube.com address=142.251.152.4 comment=$ytDnsComment
/ip dns static add name=youtube.com address=142.251.153.4 comment=$ytDnsComment
/ip dns static add name=youtube.com address=142.251.154.4 comment=$ytDnsComment
/ip dns static add name=youtube.com address=142.251.155.4 comment=$ytDnsComment
/ip dns static add name=youtube.com address=142.251.156.4 comment=$ytDnsComment
/ip dns static add name=youtube.com address=142.251.157.4 comment=$ytDnsComment

/ip dns static add name=www.youtube.com address=142.251.150.4 comment=$ytDnsComment
/ip dns static add name=www.youtube.com address=142.251.151.4 comment=$ytDnsComment
/ip dns static add name=www.youtube.com address=142.251.152.4 comment=$ytDnsComment
/ip dns static add name=www.youtube.com address=142.251.153.4 comment=$ytDnsComment
/ip dns static add name=www.youtube.com address=142.251.154.4 comment=$ytDnsComment
/ip dns static add name=www.youtube.com address=142.251.155.4 comment=$ytDnsComment
/ip dns static add name=www.youtube.com address=142.251.156.4 comment=$ytDnsComment
/ip dns static add name=www.youtube.com address=142.251.157.4 comment=$ytDnsComment

/ip dns static add name=m.youtube.com address=173.194.221.100 comment=$ytDnsComment
/ip dns static add name=m.youtube.com address=173.194.221.101 comment=$ytDnsComment
/ip dns static add name=m.youtube.com address=173.194.221.102 comment=$ytDnsComment
/ip dns static add name=m.youtube.com address=173.194.221.113 comment=$ytDnsComment
/ip dns static add name=m.youtube.com address=173.194.221.138 comment=$ytDnsComment
/ip dns static add name=m.youtube.com address=173.194.221.139 comment=$ytDnsComment

/ip dns cache flush

# --- quick verification (optional; remove the lines if you do not want output) ---
# /ip firewall nat print stats where comment=$ytNatComment
# /ip firewall filter print stats where comment=$ytQuicComment
# /ipv6 firewall filter print stats where comment=$ytIpv6Comment
# :put [:len [/ip firewall address-list find list=$ytList]]
