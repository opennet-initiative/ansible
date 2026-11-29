# {{ ansible_managed }}

DocumentRoot {{ mediawiki_path_lib }}

# Favicon auch unter /favicon.ico bereitstellen (Datei liegt in images/)
Alias /favicon.ico {{ mediawiki_path_lib }}/images/favicon.ico

RewriteEngine On

RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-f
RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-d
RewriteRule ^/?images/thumb/[0-9a-f]/[0-9a-f][0-9a-f]/([^/]+)/([0-9]+)px-.*$ %{DOCUMENT_ROOT}/thumb.php?f=$1&width=$2 [L,QSA,B]

RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-f
RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-d
RewriteRule ^/?images/thumb/archive/[0-9a-f]/[0-9a-f][0-9a-f]/([^/]+)/([0-9]+)px-.*$ %{DOCUMENT_ROOT}/thumb.php?f=$1&width=$2&archived=1 [L,QSA,B]

# 1. Ausnahme für physisch existierende Dateien/Ordner (api.php, load.php, skins, etc.)
# Verhindert die Endlos-Lade-Schleife der Live-Suche!
RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-f
RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-d

# 2. Leitet alles, was auf /wiki/ zugreift, intern an die index.php weiter [QSA sorgt für Suchparameter]
RewriteRule ^/?wiki(/(.*))?$ /index.php?title=$2 [L,QSA]

# 3. Optionale Weiterleitung: Wenn jemand nur die nackte Domain aufruft, zur Hauptseite schicken
RewriteRule ^/*$ /index.php [L,QSA]

<Directory {{ mediawiki_path_lib }}/>
	Options +FollowSymLinks
	AllowOverride All
	Require all granted
</Directory>

# some directories must be protected
# php_admin_flag ist eine mod_php-Direktive. Auf diesem Host laeuft PHP
# ueber php-fpm (proxy_fcgi), deshalb PHP-Dateien hier direkt verbieten.
<Directory {{ mediawiki_path_lib }}/config>
	Options -FollowSymLinks
	AllowOverride None
    <FilesMatch "\.(?i:php[0-9]?|phtml|phar)$">
        Require all denied
    </FilesMatch>
</Directory>
<Directory {{ mediawiki_path_lib }}/images>
	Options -FollowSymLinks
	AllowOverride None
    <FilesMatch "\.(?i:php[0-9]?|phtml|phar)$">
        Require all denied
    </FilesMatch>
</Directory>
<Directory {{ mediawiki_path_lib }}/upload>
	Options -FollowSymLinks
	AllowOverride None
    <FilesMatch "\.(?i:php[0-9]?|phtml|phar)$">
        Require all denied
    </FilesMatch>
</Directory>
