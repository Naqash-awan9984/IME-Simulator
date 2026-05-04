# Ria PayOrders Simulator

UAT URL: https://mt-staging.dandelionpayments.com
SIMULATOR URL: http://localhost:9012

This workspace now includes a local simulator for the three endpoints you asked for:

- `POST /Authentication/oauth2/token`
- `GET /PayOrders/Orders/Downloadable`
- `POST /PayOrders/Orders/Downloadable/Status`

The simulator follows the curl file and the PDF notes for these behaviors:

- validates required headers and body fields
- enforces `ria-AgentId = 48304311`
- generates fresh downloadable orders on every request
- returns either a single object or an array for `Response.Order`
- supports Bank Deposit (`2`), Mobile Wallet (`34`), and Home Delivery (`3`)
- validates reject statuses against a reject-code list from the document
- randomizes beneficiary details for each generated order while keeping required fields populated

## Run

```powershell
d:/BIPL/Simulators/Ria-simulator/.venv/Scripts/python.exe d:/BIPL/Simulators/Ria-simulator/simulator.py
```

The simulator reads settings from [ria_simulator_config.json](d:/BIPL/Simulators/Ria-simulator/ria_simulator_config.json).

Optional environment variables:

- `RIA_SIM_CONFIG_PATH` custom config file path
- `RIA_SIM_PORT` overrides config `port`
- `RIA_SIM_DOWNLOAD_BATCH_SIZE` overrides config `download_batch_size`
- `RIA_SIM_MAX_NON_EMPTY_DOWNLOAD_CALLS` overrides config `max_non_empty_download_calls`
- `RIA_SIM_DOWNLOAD_DELAY_MS` overrides config `download_delay_ms`
- `RIA_SIM_STATUS_DELAY_MS` overrides config `status_delay_ms`
- `IME_SIM_CONFIRM_API_FAILED` overrides config `confirm_api_failed`
- `IME_SIM_USE_CANCEL_RESPONSE_IMD_ACCOUNT` overrides config `use_cancel_response_imd_account`
- `RIA_SIM_LOG_DIR` overrides config `log_dir`
- `RIA_SIM_TOKEN_SIGNING_KEY` overrides config `token_signing_key`
- `RIA_SIM_LAST_ORDER_NO` overrides config `last_order_no`
- `RIA_SIM_LAST_PIN_NO` overrides config `last_pin_no`

Default config file:

```json
{
  "port": 9099,
  "download_batch_size": 100,
  "max_non_empty_download_calls": 4,
  "download_delay_ms": 0,
  "status_delay_ms": 0,
  "confirm_api_failed": false,
  "use_cancel_response_imd_account": false,
  "log_dir": "logs",
  "token_signing_key": "",
  "last_order_no": "",
  "last_pin_no": ""
}
```

Token behavior:

- access token validity is checked from token expiry time
- if simulator restarts, a not-expired token remains valid
- new token is required only after token expiry
- token signing key defaults to client secret when `token_signing_key` is empty

Order and PIN continuation after restart:

- set `last_order_no` and/or `last_pin_no` in config before starting simulator
- simulator extracts serial and continues with `+1` from the highest serial value
- example: set `last_order_no` to `HD12000000012`, next generated order number starts from serial `13`

## Local Base URL

```text
http://127.0.0.1:9099
```

## 1. Token

```powershell
curl --location "http://127.0.0.1:9099/Authentication/oauth2/token" ^
  --header "Ocp-Apim-Subscription-Key: 138287a95f794818b7e72a1aad3622b3" ^
  --header "Accept-Language: en-US" ^
  --header "Content-Type: application/x-www-form-urlencoded" ^
  --data-urlencode "grant_type=client_credentials" ^
  --data-urlencode "client_id=48304311" ^
  --data-urlencode "client_Secret=PUtpEOA9r90b" ^
  --data-urlencode "operational_Country=PK"
```

## 2. Downloadable Orders

Use the access token returned from the token API.

```powershell
curl --location "http://127.0.0.1:9099/PayOrders/Orders/Downloadable" ^
  --header "x-correlation-id: 351f7184-16e4-4aca-a678-f6e623f762e4" ^
  --header "x-fapi-financial-id: PK28X9" ^
  --header "x-idempotency-key: 0053c524-c105-4441-aa60-38ef0261fd06" ^
  --header "Ocp-Apim-Subscription-Key: 8df13df1d94a41cbb470c54540e1fffd" ^
  --header "ria-CallerCorrelationId: 123406789" ^
  --header "Accept-Language: en-US" ^
  --header "Host: 127.0.0.1:9099" ^
  --header "ria-CallDateTimeLocal: 20260417170505" ^
  --header "ria-AgentId: 48304311" ^
  --header "ria-CallerDeviceType: Computer" ^
  --header "ria-ApiVersion: v1" ^
  --header "Authorization: YOUR_ACCESS_TOKEN" ^
  --header "RequestType: OrdersForDownload"
```

Behavior:

- each download call generates a new batch of orders for the agent
- batch size follows a repeating sequence: `1, 2, 3, 4, 0` and then starts again from `1`
- in each cycle, the fifth call returns no order and responds with an empty `Response.Order`
- generated orders contain randomized beneficiary details with required fields populated
- every generated order number and PIN is unique and is never reused in later responses
- generated orders are stored in memory so later status updates can be sent for those order numbers
- if exactly one order is generated, `Response.Order` is a single object
- if multiple orders are generated, `Response.Order` is an array
- detailed request and response logs are written to the simulator console and dated log files
- configurable artificial delay can be added to the Downloadable and Status APIs
- set `confirm_api_failed` to `true` to force the confirm/status API to return `OrderStatus: FAILED`; set it to `false` to return the normal success response

## 3. Downloaded Order Status

### Received

```powershell
curl --location "http://127.0.0.1:9099/PayOrders/Orders/Downloadable/Status" ^
  --header "ria-CallerCorrelationId: 123456789" ^
  --header "Ocp-Apim-Subscription-Key: 8df13df1d94a41cbb470c54540e1fffd" ^
  --header "Accept-Language: en-US" ^
  --header "Host: 127.0.0.1:9099" ^
  --header "ria-CallDateTimeLocal: 20260417145530" ^
  --header "ria-AgentId: 48304311" ^
  --header "Authorization: YOUR_ACCESS_TOKEN" ^
  --header "Content-Type: application/json" ^
  --data "{\"OrderStatus\":\"RECEIVED\",\"PCOrderNo\":\"MV12116604655\",\"SCOrderNo\":\"MV12116604655\",\"StatusDate\":\"20260417\",\"StatusTime\":\"133500\"}"
```

### Paid

```powershell
curl --location "http://127.0.0.1:9099/PayOrders/Orders/Downloadable/Status" ^
  --header "ria-CallerCorrelationId: 123456790" ^
  --header "Ocp-Apim-Subscription-Key: 8df13df1d94a41cbb470c54540e1fffd" ^
  --header "Accept-Language: en-US" ^
  --header "Host: 127.0.0.1:9099" ^
  --header "ria-CallDateTimeLocal: 20260417150030" ^
  --header "ria-AgentId: 48304311" ^
  --header "Authorization: YOUR_ACCESS_TOKEN" ^
  --header "Content-Type: application/json" ^
  --data "{\"OrderStatus\":\"PAID\",\"PCOrderNo\":\"MV12116604655\",\"SCOrderNo\":\"MV12116604655\",\"StatusDate\":\"20260417\",\"StatusTime\":\"140500\"}"
```

### Rejected

`REJECT` and `REJECTED` are both accepted by the simulator.

```powershell
curl --location "http://127.0.0.1:9099/PayOrders/Orders/Downloadable/Status" ^
  --header "ria-CallerCorrelationId: 123456791" ^
  --header "Ocp-Apim-Subscription-Key: 8df13df1d94a41cbb470c54540e1fffd" ^
  --header "Accept-Language: en-US" ^
  --header "Host: 127.0.0.1:9099" ^
  --header "ria-CallDateTimeLocal: 20260417150530" ^
  --header "ria-AgentId: 48304311" ^
  --header "Authorization: YOUR_ACCESS_TOKEN" ^
  --header "Content-Type: application/json" ^
  --data "{\"OrderStatus\":\"REJECTED\",\"PCOrderNo\":\"MV12122310855\",\"SCOrderNo\":\"MV12122310855\",\"StatusDate\":\"20260417\",\"StatusTime\":\"141500\",\"RejectCode\":\"1020\"}"
```

## Validation Rules Implemented

- token endpoint requires the auth subscription key and valid form fields
- downloadable orders require `ria-CallerCorrelationId`, `ria-CallDateTimeLocal`, `ria-AgentId`, `ria-ApiVersion`, `Host`, `Authorization`, and the orders subscription key
- `ria-CallerCorrelationId` must be 1 to 50 characters
- `ria-CallDateTimeLocal` must be `YYYYMMDDHHMMSS`
- status updates require JSON body fields: `OrderStatus`, `PCOrderNo`, `SCOrderNo`, `StatusDate`, `StatusTime`
- `StatusDate` must be `YYYYMMDD`
- `StatusTime` must be `HHMMSS`
- status updates are only allowed after an order has been downloaded once
- allowed status values are `RECEIVED`, `PAID`, `REJECT`, `REJECTED`
- reject statuses must include a supported reject code

## Reject Code List

| Code | Description |
| --- | --- |
| 1007 | Possible duplicate or recent transaction detected. |
| 1008 | Test transaction. |
| 1011 | Funding failed and was reverted. |
| 1012 | Funding failed and was rejected. |
| 1014 | Funding failed due to potential fraud. |
| 1017 | Beneficiary account is incorrect or cannot be located. |
| 1018 | Amount exceeds the maximum authorized amount. |
| 1020 | The account of the beneficiary is closed, inactive, or blocked therefore funds cannot be delivered. |
| 1021 | Currency is not supported or does not match the payout route. |
| 1028 | Transfer amount does not match route requirements and needs to be changed. |
| 1033 | Beneficiary has not validated the account. |
| 1051 | Beneficiary account maximum balance has been reached. |
| 1052 | Beneficiary account wallet balance limit has been reached. |

## Download Sequence

The simulator now generates orders dynamically for agent `48304311`.

- request 1 returns 1 new order
- request 2 returns 2 new orders
- request 3 returns 3 new orders
- request 4 returns 4 new orders
- request 5 returns no order

Generated orders are unique, include randomized beneficiary details, and remain available in memory for `RECEIVED`, `PAID`, or `REJECTED` status updates.

## Logging And Delay

- the simulator logs request headers, request body, response status, and response body to the console
- the simulator also writes logs under dated folders such as `logs/2026-04-17/ria-simulator.log`
- authorization values are masked in logs
- set `download_delay_ms` in the config file to add delay before the `Downloadable` response
- set `status_delay_ms` in the config file to add delay before the `Status` response
- set `log_dir` in the config file to choose where dated log folders are created
- environment variables can still override the config file when needed

Example:

```powershell
d:/BIPL/Simulators/Ria-simulator/.venv/Scripts/python.exe d:/BIPL/Simulators/Ria-simulator/simulator.py
```

Example config:

```json
{
  "port": 9099,
  "download_batch_size": 100,
  "max_non_empty_download_calls": 4,
  "download_delay_ms": 1500,
  "status_delay_ms": 2000,
  "log_dir": "logs"
}
```
