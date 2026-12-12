FROM php:8.4-cli AS sdk-builder

# ext-brotli (kjdev/php-ext-brotli, the PECL `brotli` extension, linked against the
# system libbrotli) is optional for php-sdk: with it, ReactHttpClient, which the
# wrapper injects, advertises and decodes br on the context GET (contextFetchBrotli).
# Without it ReactHttpClient offers gzip only; the curl HTTPClient gets br from libcurl.
ARG PHP_EXT_BROTLI_VERSION=0.18.2
RUN apt-get update && apt-get install -y \
    git \
    unzip \
    curl \
    libcurl4-openssl-dev \
    libbrotli-dev \
    $PHPIZE_DEPS \
    && docker-php-ext-install curl \
    && curl -fsSL "https://github.com/kjdev/php-ext-brotli/archive/refs/tags/${PHP_EXT_BROTLI_VERSION}.tar.gz" | tar xz -C /tmp \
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

EXPOSE 3000

CMD ["php", "server.php"]
