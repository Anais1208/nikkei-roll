#!/bin/sh
# Carga los secretos en Vault y crea un token POR SERVICIO con una politica de
# solo lectura sobre sus propios secretos (privilegio minimo).
set -e
until vault status >/dev/null 2>&1; do echo "esperando a Vault..."; sleep 1; done

vault kv put secret/jwt-signing-key value="$JWT_SIGNING_KEY"
vault kv put secret/clients-caller-auth value="$CLIENTS_CALLER_AUTH"
vault kv put secret/clients-caller-gateway value="$CLIENTS_CALLER_GATEWAY"
vault kv put secret/inventory-caller-gateway value="$INVENTORY_CALLER_GATEWAY"
vault kv put secret/inventory-caller-orders value="$INVENTORY_CALLER_ORDERS"
vault kv put secret/orders-caller-gateway value="$ORDERS_CALLER_GATEWAY"
vault kv put secret/orders-caller-payments value="$ORDERS_CALLER_PAYMENTS"
vault kv put secret/payments-caller-gateway value="$PAYMENTS_CALLER_GATEWAY"
vault kv put secret/payments-webhook-secret value="$PAYMENTS_WEBHOOK_SECRET"
vault kv put secret/graphql-caller-gateway value="$GRAPHQL_CALLER_GATEWAY"
vault kv put secret/inventory-caller-graphql value="$INVENTORY_CALLER_GRAPHQL"
vault kv put secret/orders-caller-graphql value="$ORDERS_CALLER_GRAPHQL"
vault kv put secret/clients-caller-graphql value="$CLIENTS_CALLER_GRAPHQL"
vault kv put secret/analytics-caller-gateway value="$ANALYTICS_CALLER_GATEWAY"
vault kv put secret/orders-caller-analytics value="$ORDERS_CALLER_ANALYTICS"
vault kv put secret/db-auth password="$DB_PASS_AUTH"
vault kv put secret/db-clients password="$DB_PASS_CLIENTS"
vault kv put secret/db-inventory password="$DB_PASS_INVENTORY"
vault kv put secret/db-orders password="$DB_PASS_ORDERS"
vault kv put secret/db-payments password="$DB_PASS_PAYMENTS"

# auth: firma JWT, su base, y la credencial con la que llama a clients
vault policy write auth - <<'POL'
path "secret/data/jwt-signing-key"      { capabilities = ["read"] }
path "secret/data/db-auth"              { capabilities = ["read"] }
path "secret/data/clients-caller-auth"  { capabilities = ["read"] }
POL

# clients: su base y las credenciales de quienes pueden llamarlo (para verificarlas)
vault policy write clients - <<'POL'
path "secret/data/db-clients"              { capabilities = ["read"] }
path "secret/data/clients-caller-auth"     { capabilities = ["read"] }
path "secret/data/clients-caller-gateway"  { capabilities = ["read"] }
path "secret/data/clients-caller-graphql"  { capabilities = ["read"] }
POL

# inventory: su base y la credencial del gateway para verificarla
vault policy write inventory - <<'POL'
path "secret/data/db-inventory"                { capabilities = ["read"] }
path "secret/data/inventory-caller-gateway"    { capabilities = ["read"] }
path "secret/data/inventory-caller-orders"     { capabilities = ["read"] }
path "secret/data/inventory-caller-graphql"    { capabilities = ["read"] }
POL

# orders: su base; credenciales de quienes la llaman (gateway, payments) y con la que llama a inventory
vault policy write orders - <<'POL'
path "secret/data/db-orders"                   { capabilities = ["read"] }
path "secret/data/orders-caller-gateway"       { capabilities = ["read"] }
path "secret/data/orders-caller-payments"      { capabilities = ["read"] }
path "secret/data/inventory-caller-orders"     { capabilities = ["read"] }
path "secret/data/orders-caller-graphql"       { capabilities = ["read"] }
path "secret/data/orders-caller-analytics"     { capabilities = ["read"] }
POL

# payments: su base, secreto del webhook, credencial del gateway y con la que llama a orders
vault policy write payments - <<'POL'
path "secret/data/db-payments"                 { capabilities = ["read"] }
path "secret/data/payments-caller-gateway"     { capabilities = ["read"] }
path "secret/data/orders-caller-payments"      { capabilities = ["read"] }
path "secret/data/payments-webhook-secret"     { capabilities = ["read"] }
POL

# gateway: clave para VERIFICAR JWT y las credenciales con las que llama a clients e inventory
vault policy write gateway - <<'POL'
path "secret/data/jwt-signing-key"             { capabilities = ["read"] }
path "secret/data/clients-caller-gateway"      { capabilities = ["read"] }
path "secret/data/inventory-caller-gateway"    { capabilities = ["read"] }
path "secret/data/orders-caller-gateway"       { capabilities = ["read"] }
path "secret/data/payments-caller-gateway"     { capabilities = ["read"] }
path "secret/data/graphql-caller-gateway"      { capabilities = ["read"] }
path "secret/data/analytics-caller-gateway"    { capabilities = ["read"] }
POL

# graphql: credencial del gateway (para verificarla) y una credencial PROPIA por cada servicio que consulta
vault policy write graphql - <<'POL'
path "secret/data/graphql-caller-gateway"      { capabilities = ["read"] }
path "secret/data/inventory-caller-graphql"    { capabilities = ["read"] }
path "secret/data/orders-caller-graphql"       { capabilities = ["read"] }
path "secret/data/clients-caller-graphql"      { capabilities = ["read"] }
POL

# analytics: credencial del gateway (para verificarla) y la propia con la que lee agregados de orders
vault policy write analytics - <<'POL'
path "secret/data/analytics-caller-gateway"    { capabilities = ["read"] }
path "secret/data/orders-caller-analytics"     { capabilities = ["read"] }
POL

vault token create -policy=auth    -period=720h -field=token > /tokens/auth/token
vault token create -policy=clients -period=720h -field=token > /tokens/clients/token
vault token create -policy=inventory -period=720h -field=token > /tokens/inventory/token
vault token create -policy=orders    -period=720h -field=token > /tokens/orders/token
vault token create -policy=payments  -period=720h -field=token > /tokens/payments/token
vault token create -policy=graphql   -period=720h -field=token > /tokens/graphql/token
vault token create -policy=analytics -period=720h -field=token > /tokens/analytics/token
vault token create -policy=gateway   -period=720h -field=token > /tokens/gateway/token
chmod 0444 /tokens/auth/token /tokens/clients/token /tokens/inventory/token /tokens/gateway/token /tokens/orders/token /tokens/payments/token /tokens/graphql/token /tokens/analytics/token
echo "Vault listo: secretos y tokens por servicio creados."
