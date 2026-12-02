# Internet2/InCommon publishes both amd64 and arm64 in this manifest (2026-11-18).
FROM i2incommon/shib-idp:5.2.3_20261117_rocky9_multiarch@sha256:2dacee78da07113856e6ccf5d8acdf7f00db4f8fdf4d3a617265fc38fb50d3c6

RUN /opt/shibboleth-idp/bin/module.sh -t idp.authn.Password \
    || /opt/shibboleth-idp/bin/module.sh -e idp.authn.Password
COPY attribute-filter.xml attribute-resolver.xml metadata-providers.xml relying-party.xml logback.xml /opt/shibboleth-idp/conf/
COPY password-authn-config.xml /opt/shibboleth-idp/conf/authn/
COPY iki-sp.xml /opt/shibboleth-idp/metadata/
RUN chown -R 10001:10001 /opt/shibboleth-idp /usr/local/tomcat
COPY start.sh server.xml /opt/dev-idp/

USER 10001:10001
ENTRYPOINT ["bash", "/opt/dev-idp/start.sh"]
HEALTHCHECK NONE
EXPOSE 8081
