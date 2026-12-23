# Managed by CinemataCMS deployment tooling.
server {
    listen 80 ;
    server_name localhost;

    gzip on;
    access_log /var/log/cinematacms/nginx/mediacms.io.access.log cinematacms;

    error_log  /var/log/cinematacms/nginx/mediacms.io.error.log  warn;

#    # redirect to https if logged in
#    if ($http_cookie ~* "sessionid") {
#        rewrite  ^/(.*)$  https://localhost/$1  permanent;
#    }

#    # redirect basic forms to https
#    location ~ (login|login_form|register|mail_password_form)$ {
#        rewrite  ^/(.*)$  https://localhost/$1  permanent;
#    }

    location /static/ {
        alias /home/cinemata/cinematacms/static_collected/;
    }

    # Internal locations for X-Accel-Redirect - not accessible externally
    location /internal/media/original/ {
        internal;
        alias /home/cinemata/cinematacms/media_files/original/;

        # Enable efficient file serving
        sendfile on;
        tcp_nopush on;
        tcp_nodelay on;

        # Django sets Cache-Control for each file, so no expires here
        add_header X-Content-Type-Options nosniff;
    }

    location /internal/media/ {
        internal;
        alias /home/cinemata/cinematacms/media_files/;

        # Enable efficient file serving
        sendfile on;
        tcp_nopush on;
        tcp_nodelay on;

        # Django sets Cache-Control for each file, so no expires here
        add_header X-Content-Type-Options nosniff;
    }

    # All media requests now go through Django for authentication
    # Django will use X-Accel-Redirect to serve files efficiently

    include /etc/nginx/snippets/cinematacms-metrics.conf;
    include /etc/nginx/snippets/cinematacms-rate-limits.conf;
    include /etc/nginx/snippets/cinematacms-websocket.conf;

    location / {


        include /etc/nginx/snippets/cinematacms-proxy.conf;
        proxy_read_timeout 900s;
        proxy_send_timeout 300s;
        proxy_request_buffering on;
        proxy_pass http://cinematacms_app;
    }
}

server {
    listen 443 ssl;
    server_name localhost;

    ssl_certificate_key  /etc/cinematacms/tls/placeholder-privkey.pem;
    ssl_certificate  /etc/cinematacms/tls/placeholder-fullchain.pem;
    ssl_dhparam /etc/nginx/dhparams/dhparams.pem;

    ssl_protocols TLSv1.2 TLSv1.3; # Dropping SSLv3, ref: POODLE
    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:DHE-RSA-AES128-GCM-SHA256:DHE-RSA-AES256-GCM-SHA384;
    ssl_ecdh_curve X25519:P-256:P-384;
    ssl_prefer_server_ciphers on;

    gzip on;
    access_log /var/log/cinematacms/nginx/mediacms.io.access.log cinematacms;

    error_log  /var/log/cinematacms/nginx/mediacms.io.error.log  warn;

    location /static/ {
        alias /home/cinemata/cinematacms/static_collected/;
    }

    # Internal locations for X-Accel-Redirect - not accessible externally
    location /internal/media/original/ {
        internal;
        alias /home/cinemata/cinematacms/media_files/original/;

        # Enable efficient file serving
        sendfile on;
        tcp_nopush on;
        tcp_nodelay on;

        # Django sets Cache-Control for each file, so no expires here
        add_header X-Content-Type-Options nosniff;
    }

    location /internal/media/ {
        internal;
        alias /home/cinemata/cinematacms/media_files/;

        # Enable efficient file serving
        sendfile on;
        tcp_nopush on;
        tcp_nodelay on;

        # Django sets Cache-Control for each file, so no expires here
        add_header X-Content-Type-Options nosniff;
    }

    # All media requests now go through Django for authentication
    # Django will use X-Accel-Redirect to serve files efficiently

    include /etc/nginx/snippets/cinematacms-metrics.conf;
    include /etc/nginx/snippets/cinematacms-rate-limits.conf;
    include /etc/nginx/snippets/cinematacms-websocket.conf;

    location / {

        include /etc/nginx/snippets/cinematacms-proxy.conf;
        proxy_read_timeout 900s;
        proxy_send_timeout 300s;
        proxy_request_buffering on;
        proxy_pass http://cinematacms_app;
    }
}
