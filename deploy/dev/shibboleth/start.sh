#!/usr/bin/env bash
# Run the pinned image's IdP on HTTP like Keycloak in the dev cluster.
set -euo pipefail
idp=http://shibboleth.iki.localhost:8081/idp
credentials=/dev-idp-credentials

export CATALINA_BASE=/tmp/tomcat
mkdir -p "$CATALINA_BASE/"{bin,conf,logs,temp,webapps,work}
# This fixture uses the supplied heap size and console logging.
touch "$CATALINA_BASE/bin/setenv.sh"
cp -R "$CATALINA_HOME/conf/." "$CATALINA_BASE/conf"
cp /opt/dev-idp/server.xml "$CATALINA_BASE/conf/server.xml"
ln -sf /opt/shibboleth-idp/war/idp.war "$CATALINA_BASE/webapps/idp.war"

signing_cert=$(sed '/^-----/d' "$credentials/signing-cert" | tr -d '\r\n')
cat > /tmp/idp-metadata.xml <<XML
<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata"
  xmlns:ds="http://www.w3.org/2000/09/xmldsig#"
  xmlns:shibmd="urn:mace:shibboleth:metadata:1.0" entityID="$idp/shibboleth">
  <md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">
    <md:Extensions><shibmd:Scope regexp="false">campus.iki.test</shibmd:Scope></md:Extensions>
    <md:KeyDescriptor use="signing">
      <ds:KeyInfo><ds:X509Data><ds:X509Certificate>$signing_cert</ds:X509Certificate></ds:X509Data></ds:KeyInfo>
    </md:KeyDescriptor>
    <md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"
      Location="$idp/profile/SAML2/Redirect/SSO"/>
  </md:IDPSSODescriptor>
</md:EntityDescriptor>
XML

JAVA_OPTS="-Xmx448m -Didp.home=/opt/shibboleth-idp -Didp.entityID=$idp/shibboleth"
JAVA_OPTS+=" -Didp.scope=campus.iki.test -Didp.cookie.secure=false -Didp.session.enabled=true"
# Use a server-side IdP session so the scripted setup and Chromium both see
# the same password flow. Keep it available over the fixture's HTTP origin.
JAVA_OPTS+=" -Didp.storage.htmlLocalStorage=false -Didp.session.StorageService=shibboleth.StorageService"
JAVA_OPTS+=" -Didp.session.cookieName=shib_idp_session"
JAVA_OPTS+=" -Didp.authn.flows=Password -Didp.entityID.metadataFile=/tmp/idp-metadata.xml"
JAVA_OPTS+=" -Didp.signing.key=$credentials/signing-key -Didp.signing.cert=$credentials/signing-cert"
export JAVA_OPTS
exec "$CATALINA_HOME/bin/catalina.sh" run
