FROM registry.fedoraproject.org/fedora-minimal:43 AS builder

RUN microdnf install -y python3 python3-pip krb5-devel gcc python3-devel \
    && microdnf clean all

COPY . /app
WORKDIR /app
RUN python3 -m pip install --no-cache-dir --break-system-packages --prefix=/install ".[kerberos,tasks]"

FROM registry.fedoraproject.org/fedora-minimal:43

RUN microdnf install -y python3 krb5-workstation krb5-libs \
    && microdnf clean all

COPY --from=builder /install /usr/local

RUN printf '[libdefaults]\n\
    dns_lookup_realm = true\n\
    dns_lookup_kdc = true\n\
    default_ccache_name = FILE:/tmp/krb5cc_0\n\
    forwardable = true\n\
    rdns = false\n\
    udp_preference_limit = 0\n' > /etc/krb5.conf

COPY entrypoint.sh /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
