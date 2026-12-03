# Internet2/InCommon publishes both amd64 and arm64 in this manifest (2026-11-18).
FROM i2incommon/shib-idp:5.2.3_20261117_rocky9_multiarch@sha256:2dacee78da07113856e6ccf5d8acdf7f00db4f8fdf4d3a617265fc38fb50d3c6

RUN /opt/shibboleth-idp/bin/module.sh -t idp.authn.Password \
    || /opt/shibboleth-idp/bin/module.sh -e idp.authn.Password
COPY attribute-filter.xml attribute-resolver.xml metadata-providers.xml relying-party.xml logback.xml /opt/shibboleth-idp/conf/
COPY password-authn-config.xml /opt/shibboleth-idp/conf/authn/
COPY iki-sp.xml /opt/shibboleth-idp/metadata/
# Tomcat's flow session also has to work on the dev cluster's HTTP origin.
# Its cookie is declared in the WAR separately from Shibboleth's idp.cookie.secure.
RUN mkdir -p /tmp/dev-war/WEB-INF \
    && unzip -p /opt/shibboleth-idp/war/idp.war WEB-INF/web.xml > /tmp/dev-war/WEB-INF/web.xml \
    && sed -i '/<cookie-config>/,/<\/cookie-config>/{s/__Host-JSESSIONID/JSESSIONID/;s/<secure>true/<secure>false/;s/>None</>Lax</;}' /tmp/dev-war/WEB-INF/web.xml \
    && jar --update --file /opt/shibboleth-idp/war/idp.war -C /tmp/dev-war WEB-INF/web.xml \
    && rm -r /tmp/dev-war \
    && chown -R 10001:10001 /opt/shibboleth-idp /usr/local/tomcat
COPY start.sh server.xml /opt/dev-idp/

USER 10001:10001
ENTRYPOINT ["bash", "/opt/dev-idp/start.sh"]
HEALTHCHECK NONE
EXPOSE 8081
