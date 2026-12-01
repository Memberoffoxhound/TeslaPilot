# Nav2Pilot phone RPCs, registered when athenad imports this module
from openpilot.common.params import Params
from openpilot.selfdrive.navigation.nav2pilot.mapbox import MAPBOX_TOKEN_PARAM, valid_mapbox_token
from openpilot.selfdrive.navigation.nav2pilot.waypoints import DESTINATION_PARAM, MAX_WAYPOINTS, parse_waypoints
from openpilot.system.athena.rpc import boolean, dispatcher, either, list_of, number, one_of, regex, struct

COORDINATE = {"latitude": number(-90, 90), "longitude": number(-180, 180)}
# a Mapbox token of any kind (pk., sk., tk.), or "": a secret one passes here to be refused with its reason below
ANY_TOKEN = regex(r"([a-z]{2}\.[A-Za-z0-9_.=-]{1,509})?")


@dispatcher.add_method(**COORDINATE, waypoints=either(one_of(None), list_of(struct(COORDINATE, {"via": boolean}))))
def setNavRoute(latitude: float, longitude: float, waypoints: list | None = None) -> dict[str, int | str]:
  # the validators already range-check every coordinate; only the waypoint count is left
  parsed = parse_waypoints(waypoints)
  if parsed is None:
    return {"success": 0, "error": f"Invalid waypoints (at most {MAX_WAYPOINTS}, each with latitude, longitude and an optional via flag)"}

  destination: dict = {"latitude": float(latitude), "longitude": float(longitude)}
  if parsed:
    destination["waypoints"] = parsed
  Params().put(DESTINATION_PARAM, destination, block=True)
  return {"success": 1}


@dispatcher.add_method(token=ANY_TOKEN)
def setMapboxToken(token: str) -> dict[str, int | str]:
  # "" removes the token; an unchanged one is not rewritten
  params = Params()
  if token == "":
    params.remove(MAPBOX_TOKEN_PARAM)
    return {"success": 1}
  if not valid_mapbox_token(token):
    return {"success": 0, "error": "Invalid Mapbox token: a public token starts with pk."}
  if params.get(MAPBOX_TOKEN_PARAM) != token:
    params.put(MAPBOX_TOKEN_PARAM, token, block=True)
  return {"success": 1}
