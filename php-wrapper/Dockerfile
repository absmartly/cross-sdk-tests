FROM php:8.4-cli AS sdk-builder

# ext-brotli (kjdev/php-ext-brotli, the PECL `brotli` extension, linked against the
# system libbrotli) is optional for php-sdk: with it, both of its HTTP clients (the
# wrapper injects ReactHttpClient) advertise and decode br on the context GET
# (contextFetchBrotli). Without it they offer gzip only.
ARG PHP_EXT_BROTLI_VERSION=0.18.2
ARG PHP_EXT_BROTLI_SHA256=d79ff26c24859485166a805e4340cdebdaad6246d93e9c5eeb90ae681bc801a6
RUN apt-get update && apt-get install -y \
    git \
    unzip \
    curl \
    libcurl4-openssl-dev \
    libbrotli-dev \
    $PHPIZE_DEPS \
    && docker-php-ext-install curl \
    && curl -fsSL -o /tmp/php-ext-brotli.tar.gz "https://github.com/kjdev/php-ext-brotli/archive/refs/tags/${PHP_EXT_BROTLI_VERSION}.tar.gz" \
    && echo "${PHP_EXT_BROTLI_SHA256}  /tmp/php-ext-brotli.tar.gz" | sha256sum -c - \
    && tar xzf /tmp/php-ext-brotli.tar.gz -C /tmp && rm /tmp/php-ext-brotli.tar.gz \
    && cd "/tmp/php-ext-brotli-${PHP_EXT_BROTLI_VERSION}" && phpize && ./configure --with-libbrotli && make -j"$(nproc)" && make install \
    && docker-php-ext-enable brotli \
    && php -r 'exit(function_exists("brotli_uncompress") ? 0 : 1);' \
    && cd / && rm -rf "/tmp/php-ext-brotli-${PHP_EXT_BROTLI_VERSION}" /var/lib/apt/lists/*

COPY --from=composer:latest /usr/bin/composer /usr/bin/composer

COPY php-sdk /php-sdk

FROM sdk-builder AS tester
WORKDIR /php-sdk
RUN composer install
CMD ["composer", "test"]

FROM sdk-builder AS server
WORKDIR /app

COPY cross-sdk-tests/php-wrapper /app

RUN composer install --no-dev --optimize-autoloader

# switchback_self_test_test.php ships with the wrapper directory; running it here fails the image
# build (and so the php lane) when the switchback probe regresses.
RUN php switchback_self_test_test.php /app/vendor/autoload.php
RUN php shared_variable_keys_self_test_test.php /app/vendor/autoload.php
RUN php capabilities_test.php

EXPOSE 3000

CMD ["php", "server.php"]
