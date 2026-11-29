from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, Field

class MeasurementCreate(BaseModel):
    camera_id: str = Field(..., json_schema_extra={"example": "camera/507320"})
    timestamp: Optional[datetime] = None
    vehicle_count: int = Field(..., ge=0)
    flow_per_minute: float = Field(..., ge=0.0, allow_inf_nan=False)
    traffic_level: Optional[str] = Field(None, json_schema_extra={"example": "normal"})
    source_status: str = Field(default="live", json_schema_extra={"example": "live"})
    is_replay: bool = Field(default=False)
    window_seconds: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    validity: str = "valid"
    no_measurement_reason: Optional[str] = None
    timestamp_basis: str = "source_observation"
    replay_run_id: Optional[str] = Field(default=None, max_length=64)

class CurrentStatusResponse(BaseModel):
    camera_id: str
    camera_code: Optional[str] = None
    camera_title: str
    is_pilot: bool
    is_default: bool = False
    status: str
    vehicle_count: Optional[int] = None
    flow_per_minute: Optional[float] = None
    traffic_level: Optional[str] = None
    measurement_time: Optional[datetime] = None
    timestamp_basis: str = "source_observation"
    measurement_window_seconds: Optional[float] = None
    last_valid_time: Optional[datetime] = None
    stream_url: Optional[str] = None
    seconds_since_update: Optional[float] = None
    has_augmented_stream: bool = False
    failover_candidates: List[str] = []
    is_replay: bool = False
    recording_time: Optional[datetime] = None
    replay_run_id: Optional[str] = None
    calibrated: bool = False
    no_measurement_reason: Optional[str] = None

class SourceComplianceResponse(BaseModel):
    source_name: str
    legal_basis: str
    permitted_use: str
    data_retention: str
    ptz_mitigation: str
    gps_policy: str

class CameraItem(BaseModel):
    id: str
    camera_code: Optional[str]
    title: str
    road_name: str
    latitude: float
    longitude: float
    stream_url: Optional[str]
    is_pilot: bool
    is_default: bool = False
    current_status: str

class HistoricalPoint(BaseModel):
    timestamp: datetime
    timestamp_basis: str = "source_observation"
    window_seconds: float = 60.0
    vehicle_count: int
    flow_per_minute: float
    traffic_level: str
    source_status: str

class HistoryResponse(BaseModel):
    camera_id: str
    has_data: bool
    records: List[HistoricalPoint]
    message: Optional[str] = None

class AlertRuleCreate(BaseModel):
    camera_id: str
    session_id: Optional[str] = None
    threshold_vpm: float = Field(..., gt=0.0, allow_inf_nan=False)

class AlertRuleResponse(BaseModel):
    id: int
    session_id: Optional[str] = None
    camera_id: str
    threshold_vpm: float
    enabled: bool

class AlertEventResponse(BaseModel):
    id: int
    rule_id: Optional[int] = None
    measurement_id: Optional[int] = None
    camera_id: str
    trigger_time: datetime
    flow_at_trigger: float
    threshold_vpm: float
    reason: str
