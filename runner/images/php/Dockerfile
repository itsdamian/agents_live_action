# Sandbox image for the PHP execution template: PHP, PHPUnit and a syntax check of every file.
# Build:  docker build -t ala-sandbox-php:8.4-1 runner/images/php
FROM php:8.4-cli-bookworm@sha256:eec8e51a94704052a2f2bee0eac0338b2b7c232428c0a6cc5f7d3374165de4bf

ADD --checksum=sha256:13a8462324b7de4728ddc8be2608a0b3c8b1b5c947eaf5bfa19fb32ff7b63407 --chmod=755 \
    https://phar.phpunit.de/phpunit-12.5.51.phar /usr/local/bin/phpunit
COPY --chmod=755 php-lint /usr/local/bin/php-lint
