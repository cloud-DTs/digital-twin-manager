# Runtime Message Pipeline

Each telemetry message needs `iotDeviceId` and `time`. Other fields carry property values.
The Persister writes the processed message to DynamoDB before the Event-checker evaluates any conditions.

The [architecture](aws-resource-count-by-layer.md#mapping-between-the-paper-and-the-code) assigns storage to Layer 2 and processing to Layer 3.
The deployers use Core L3 for storage and Core L2 and IoT L2 for processing.
Solid arrows show calls or messages. Dotted arrows show configuration.

## Ingestion and property reads

```mermaid
flowchart TB
  subgraph L1["Layer 1 · Data acquisition"]
    InitValues["InitValuesDeployer<br/>Devices with initValue"]:::config
    Device["Physical device or simulator<br/>Client ID = Thing name"]:::external
    Policy["Shared IoT policy · IoT L1<br/>&lt;digitalTwinName&gt;-iot-policy"]:::shared
    Thing["Thing and X.509 certificate<br/>IoT L1 per device"]:::perDevice
    Broker["AWS IoT Core MQTT broker<br/>&lt;digitalTwinName&gt;/iot-data"]:::shared
    Rule["IoT topic rule<br/>Core L1"]:::shared
    Dispatcher["Dispatcher Lambda<br/>Core L1"]:::shared

    InitValues -->|"Publish at QoS 1"| Broker
    Device -->|"MQTT over TLS"| Broker
    Device -.->|"Uses"| Thing
    Policy -.->|"Attached to certificate"| Thing
    Broker --> Rule --> Dispatcher
  end

  subgraph L3["Layer 3 · Data processing"]
    Processor["Processor Lambda · IoT L2 per device<br/>Device code or default-processor"]:::perDevice
    Persister["Persister Lambda<br/>Core L2"]:::shared
    EventChecker["Event-checker Lambda<br/>Core L2"]:::shared
    Rules["config_events.json"]:::config
    Processor -->|"Processed message"| Persister
    Persister -->|"2. After PutItem succeeds<br/>send message with time"| EventChecker
    Rules -.->|"Packaged with"| EventChecker
  end

  subgraph L2["Layer 2 · Hot storage"]
    HotReader["Hot-reader Lambda<br/>Core L3 Hot"]:::shared
    HotDdb[("DynamoDB hot table<br/>Partition key = iotDeviceId<br/>Sort key = id")]:::storage
    HotReader -->|"Query by iotDeviceId<br/>and optional time range"| HotDdb
  end

  subgraph L4["Layer 4 · AWS IoT TwinMaker"]
    TwinWorkspace["TwinMaker workspace<br/>Core L4"]:::dtm
    Hierarchy["Entity and component<br/>Native iotDeviceId"]:::config
    ComponentType["Managed component type<br/>IoT L4"]:::config
    Hierarchy -.->|"Uses"| ComponentType
  end

  subgraph L5["Layer 5 · Optional visualization"]
    Grafana["Managed Grafana workspace<br/>Core L5"]:::viz
    Panels["Dashboard and TwinMaker data source<br/>Manual configuration"]:::viz
    Grafana -.->|"Hosts"| Panels
  end

  Dispatcher -->|"Route by iotDeviceId"| Processor
  Persister -->|"1. PutItem<br/>id = str(time)"| HotDdb
  Panels -->|"Panel query"| TwinWorkspace
  EventChecker -->|"Read properties for<br/>conditions and inputs"| TwinWorkspace
  TwinWorkspace -->|"Read external properties"| HotReader
  HotReader -->|"GetEntity"| Hierarchy
  ComponentType -.->|"Binds reader functions"| HotReader

  classDef shared fill:#e9f4ff,stroke:#2b6cb0,color:#111;
  classDef perDevice fill:#fff1d6,stroke:#b7791f,color:#111;
  classDef config fill:#f2e8ff,stroke:#805ad5,color:#111;
  classDef storage fill:#e6ffed,stroke:#2f855a,color:#111;
  classDef dtm fill:#fff4cc,stroke:#b7791f,color:#111;
  classDef viz fill:#ffe4e6,stroke:#c53030,color:#111;
  classDef external fill:#f7fafc,stroke:#4a5568,color:#111;
```

### Message handling

- The [device](iot-device-infrastructure.md) uses the Thing name `<digitalTwinName>-<iotDeviceId>` and the certificate and key from `iot_devices_auth/<iotDeviceId>/`.
- On deployment, [InitValuesDeployer](../src/deployers/aws/init_values/init_values.py) sends one message per device that has at least one `initValue`.
  It sets other properties to `null`. During `apply`, it sends a full message only for devices with new or changed initial values.
- The [topic rule](../src/deployers/aws/core/dispatcher_iot_rule.py) selects all fields. With `DEBUG=true`, it adds `timestamp() AS iot_ingested_at_ms`.
- The [Dispatcher](../lambda_functions/core/dispatcher/lambda_function.py) invokes `<digitalTwinName>-<iotDeviceId>-processor`.
  The [processor deployer](../src/deployers/aws/iot/processor_lambda_function.py) uses `lambda_functions/processors/<iotDeviceId>/` if present.
  Otherwise, it uses the [default processor](../lambda_functions/core/default-processor/lambda_function.py), which sets `pressure` to `20`.
- The Dispatcher, Processor, and [Persister](../lambda_functions/core/persister/lambda_function.py) invoke the next Lambda asynchronously (`InvocationType="Event"`).
  The Persister replaces `time` with `id = str(time)` only in the DynamoDB item. If the write fails, it skips the Event-checker call.
  With `DEBUG=true`, it stores `db_write_started_at_ms`. It also stores `ingestion_to_write_ms` if `iot_ingested_at_ms` is an integer.

### Property reads

- The [Event-checker](../lambda_functions/core/event-checker/lambda_function.py) excludes `iotDeviceId` and `time` when it selects conditions.
  If other keys exist, at least one must match a property name in the condition.
- For each property reference, the Event-checker requests the latest value in the last 24 hours with `GetPropertyValueHistory`.
  It calls `GetPropertyValue` only if the history request raises an exception. An empty history gives no value.
- The [hierarchy deployer](../src/deployers/aws/hierarchy/twinmaker_hierarchy.py) uses `config_hierarchy.json` to set the native `iotDeviceId` on each managed TwinMaker component.
  Devices with the same schema can share a [component type](../src/deployers/aws/iot/twinmaker_component_type.py).
- The [Hot-reader](../lambda_functions/core/hot-reader/lambda_function.py) queries DynamoDB with the component's `iotDeviceId` and returns `propertyValues` through TwinMaker.
  It uses the type ID suffix only for legacy managed types without an `iotDeviceId` definition.
- The [Grafana deployer](../src/deployers/aws/core/l5.py) creates the role and workspace only if `DEPLOY_MANAGED_GRAFANA=true`. The default is `false`.
  Configure the TwinMaker data source and dashboards manually.

## Event actions and MQTT feedback

```mermaid
flowchart TB
  subgraph Checker["Event-checker Lambda · Core L2"]
    Condition{"Condition true?"}
    Skip["Skip this rule"]
    Lookup["Resolve inputs and look up<br/>action.functionName in<br/>SSM Parameter Store"]
    Targets{"Any targets?"}
    Feedback{"Feedback<br/>configured?"}
    Condition -->|"False or missing value"| Skip
    Condition -->|"Yes"| Lookup --> Targets
    Targets -->|"No or lookup error"| Feedback
  end

  Targets -->|"Yes · for each target"| Registered["Invoke a Lambda asynchronously<br/>or start a Step Functions execution<br/>if IAM permits it"]:::config
  Feedback -->|"No · invoke asynchronously"| ActionLambda["Action Lambda<br/>&lt;digitalTwinName&gt;-&lt;functionName&gt;"]:::config
  Feedback -->|"Yes · GetFunction<br/>then StartExecution"| StepFn["Step Functions<br/>lambda-chain · Core L2"]:::shared
  StepFn -->|"1. LambdaA · InputData"| ActionLambda
  StepFn -->|"2. LambdaB · on success<br/>Send event and fromA"| EventFeedback["Event-feedback Lambda<br/>Core L2"]:::shared
  EventFeedback -->|"MQTT publish at QoS 1"| FeedbackTopic["AWS IoT Core<br/>feedback.topic or<br/>&lt;digitalTwinName&gt;-&lt;iotDeviceId&gt;"]:::shared

  classDef shared fill:#e9f4ff,stroke:#2b6cb0,color:#111;
  classDef config fill:#f2e8ff,stroke:#805ad5,color:#111;
```

- For a matching `type=lambda` action, the Event-checker resolves literal inputs locally and property references through TwinMaker.
  The action payload contains the rule as `e` and the resolved input parameters.
- The Event-checker reads `/<digitalTwinName>/event-registry/<functionName>` from SSM. A nonempty `targets` list replaces the local action and feedback path.
  A missing parameter, an empty list, or a lookup error selects the local path.
- The [Event-checker role](../src/deployers/aws/core/event_checker_iam_role.py) permits calls to `<digitalTwinName>-*` and `*_pipeline` Lambda functions for configured events.
  It grants `states:StartExecution` only for `<digitalTwinName>-lambda-chain`. Other state machines require an additional grant.
- [LambdaActionsDeployer](../src/deployers/aws/event_actions/lambda_actions.py) creates the action Lambda when `external=false`. When `external=true`, the function must already exist for local execution.
- The [state machine](../src/deployers/aws/core/lambda_chain_step_function.py) passes the action input as `event` and the action result as `fromA`.
  [Event-feedback](../lambda_functions/core/event-feedback/lambda_function.py) publishes the result for `payload="action-result"`. Otherwise, it publishes the configured payload.
- If the configuration specifies `feedback.iotDeviceId`, the target topic is `<digitalTwinName>-<feedback.iotDeviceId>`. Otherwise, the target is `feedback.topic`.
  Only feedback sent to `<digitalTwinName>/iot-data` matches the ingestion rule.

## Scheduled retention

Two EventBridge rules start the movers independently. The Hot-reader reads telemetry only from the hot table.

```mermaid
flowchart TB
  HotRule["EventBridge rule<br/>Daily at 12:00 UTC"]:::shared
  ColdRule["EventBridge rule<br/>Daily at 18:00 UTC"]:::shared
  HotRule --> HotColdMover["Hot-to-cold Lambda<br/>Core L3 Hot"]:::shared
  ColdRule --> ColdArchiveMover["Cold-to-archive Lambda<br/>Core L3 Cold"]:::shared

  HotColdMover -->|"1. Query old items<br/>3. Delete saved items"| HotDdb[("DynamoDB hot table")]:::storage
  HotColdMover -->|"2. Write JSON chunks"| ColdS3[("Cold S3 bucket<br/>STANDARD_IA")]:::storage
  ColdArchiveMover -->|"1. List object versions<br/>3. Delete copied versions"| ColdS3
  ColdArchiveMover -->|"2. Copy expired versions"| ArchiveS3[("Archive S3 bucket<br/>Core L3 Archive · DEEP_ARCHIVE")]:::storage

  classDef shared fill:#e9f4ff,stroke:#2b6cb0,color:#111;
  classDef storage fill:#e6ffed,stroke:#2f855a,color:#111;
```

- The [hot-to-cold mover](../lambda_functions/core/hot-to-cold-mover/lambda_function.py) queries each device in `iot_device_ids.json`. It compares `id` with the cutoff from `hot_storage_size_in_days`.
- The [cold-to-archive mover](../lambda_functions/core/cold-to-archive-mover/lambda_function.py) compares each version's `LastModified` with the cutoff from `cold_storage_size_in_days`. It copies the oldest versions first and leaves delete markers in place.
