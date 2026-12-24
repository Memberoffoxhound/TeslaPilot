from collections.abc import Callable

from openpilot.cereal import log

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl, BigMultiParamToggle, BigToggle, BigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import SettingDescriptionDialog, wire_confirm
from openpilot.system.ui.lib.application import gui_app, MousePos
from openpilot.selfdrive.ui.layouts.settings.common import (alc_cards, lane_color_label, next_lane_color, onroad_ui_label, next_onroad_ui,
                                                            compass_size_label, next_compass_size, restart_needed_callback)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.car import tesla_step_aside
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedButton
from openpilot.selfdrive.ui import mads

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


class AutoLaneChangeConfirmPage(NavScroller):
  def __init__(self, on_confirm: Callable[[], None], brand: str | None = None):
    super().__init__()
    wire_confirm(self, "enabling\nauto lane change", alc_cards(brand), on_confirm)


class MadsConfirmPage(NavScroller):
  def __init__(self, on_confirm: Callable[[], None], brand: str | None = None):
    super().__init__()
    wire_confirm(self, "enabling\nMADS", mads.welcome_cards(brand), on_confirm)


class _ParamCycle(BigButton):
  def __init__(self, title: str, key: str, label_fn, next_fn):
    super().__init__(title, "")
    self._params = ui_state.params
    self._key = key
    self._label_fn = label_fn
    self._next_fn = next_fn
    self.refresh()

  def refresh(self):
    value = self._label_fn(self._params)
    if value != self.value:
      self.set_value(value)

  def show_event(self):
    super().show_event()
    self.refresh()

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    self._params.put(self._key, self._next_fn(self._params), block=True)
    self.refresh()


class ThemeLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._scroller.add_widgets([
      _ParamCycle("onroad UI", "CustomOnroadUi", onroad_ui_label, next_onroad_ui),
      _ParamCycle("compass size", "CompassSize", compass_size_label, next_compass_size),
      _ParamCycle("theme", "LaneColor", lane_color_label, next_lane_color),
    ])


class DrivingLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._personality_toggle = BigMultiParamToggle("driving personality", "LongitudinalPersonality", ["aggressive", "standard", "relaxed"],
                                                   description="Standard is recommended.\n" +
                                                               "Aggressive follows closer, with firmer gas and braking.\n" +
                                                               "Relaxed follows at the same distance as Standard, with gentler acceleration.\n" +
                                                               "Use the steering wheel distance button on supported cars.")
    self._alc_btn = BigToggle("auto lane change", initial_state=ui_state.params.get_bool("AutoLaneChangeEnabled"),
                              toggle_callback=self._on_alc)
    self._ssa_toggle = BigParamControl("set speed assist", "SetSpeedAssist",
                                       description="Accelerate up to the set speed, or the following distance behind a lead,\n" +
                                                   "when the driving model would drive slower. The model still decides when to slow down.\n" +
                                                   "Needs openpilot longitudinal control.")
    self._ssa_toggle.set_enabled(lambda: ui_state.has_longitudinal_control)
    self._initial_cruise_speed = InitialCruiseSpeedButton()

    # MADS, changes only offroad; sub-options only for the car's brand
    self._mads_btn = BigToggle("MADS", initial_state=ui_state.params.get_bool("Mads"), toggle_callback=self._on_mads,
                               description=mads.toggle_description(None))
    # Tesla adds the brake note, so read the brand when the description opens
    self._mads_btn.set_long_press_callback(lambda: gui_app.push_widget(SettingDescriptionDialog("MADS", mads.toggle_description(self._brand()))))
    self._mads_main_cruise = BigParamControl("MADS with main cruise", mads.MAIN_CRUISE,
                                             description="Turning main cruise on also turns MADS on.\n" +
                                                         "Without a MADS button on the wheel, turning this off keeps MADS from engaging.")
    self._mads_unified = BigParamControl("MADS with cruise", mads.UNIFIED,
                                         description="Engaging cruise also engages MADS.\n" +
                                                     "MADS then stays on until you turn it off with its button or turn the car off.")
    self._mads_brake = BigMultiParamToggle("MADS on brake", mads.STEERING_MODE, mads.STEERING_MODES,
                                           description="Choose how lane centering behaves after you press the brake pedal.\n" +
                                                       "Remain active: it stays active when the brake pedal is pressed.\n" +
                                                       "Pause: it pauses when the brake pedal is pressed.\n" +
                                                       "Disengage: it disengages when the brake pedal is pressed.")
    self._mads_screen = BigMultiParamToggle("MADS screen button", mads.SCREEN_BUTTON, mads.SCREEN_BUTTONS,
                                            select_callback=lambda _: self._refresh_mads(),
                                            description="Touch the Tesla screen with this many fingers to turn MADS on or off.")
    self._mads_visible: set[str] = set()
    for key, w in ((mads.MAIN_CRUISE, self._mads_main_cruise), (mads.UNIFIED, self._mads_unified),
                   (mads.STEERING_MODE, self._mads_brake), (mads.SCREEN_BUTTON, self._mads_screen)):
      w.set_visible(lambda k=key: ui_state.mads_enabled and k in self._mads_visible)
    for w in (self._mads_btn, self._mads_main_cruise, self._mads_unified, self._mads_brake, self._mads_screen):
      w.set_enabled(lambda: not ui_state.started)
    self._initial_cruise_speed.set_visible(lambda: ui_state.CP is not None and ui_state.has_longitudinal_control and not ui_state.CP.pcmCruise)
    ldw_toggle = BigParamControl("lane departure warnings", "IsLdwEnabled",
                                 description="Warn when you drift across a detected lane line.\n" +
                                             "Only above 31 mph (50 km/h), with no turn signal.")
    always_on_dm_toggle = BigParamControl("always-on driver monitor", "AlwaysOnDM", description="Monitor the driver even when openpilot is not engaged.")
    step_aside_toggle = BigParamControl("step aside for tesla fsd", tesla_step_aside.PARAM_ENABLED, toggle_callback=restart_needed_callback,
                                        description="When Tesla Autosteer or FSD is selected or driving (or Summon),\n" +
                                                    "openpilot steps aside: relay open, nothing sent,\n" +
                                                    "screen off after a 5 s alert. Back when Tesla is on TACC.")
    drive_summary_toggle = BigParamControl("drive summary", "DriveSummary",
                                           description="Show a summary card when a drive ends or the car is put in Park.")
    enable_openpilot = BigParamControl("enable openpilot", "OpenpilotEnabledToggle", toggle_callback=restart_needed_callback,
                                       description="Enable to use openpilot driver assistance.\n" +
                                                   "Disable to use your car's stock driver assistance.")

    self._scroller.add_widgets([
      self._alc_btn,
      self._personality_toggle,
      self._ssa_toggle,
      self._initial_cruise_speed,
      self._mads_btn,
      self._mads_main_cruise,
      self._mads_unified,
      self._mads_brake,
      self._mads_screen,
      always_on_dm_toggle,
      ldw_toggle,
      step_aside_toggle,
      drive_summary_toggle,
      enable_openpilot,
    ])

    # Toggle lists
    self._refresh_toggles = (
      ("AutoLaneChangeEnabled", self._alc_btn),
      ("SetSpeedAssist", self._ssa_toggle),
      ("Mads", self._mads_btn),
      (mads.MAIN_CRUISE, self._mads_main_cruise),
      (mads.UNIFIED, self._mads_unified),
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", always_on_dm_toggle),
      (tesla_step_aside.PARAM_ENABLED, step_aside_toggle),
      ("DriveSummary", drive_summary_toggle),
      ("OpenpilotEnabledToggle", enable_openpilot),
    )

    step_aside_toggle.set_enabled(lambda: not ui_state.engaged)
    step_aside_toggle.set_visible(lambda: self._brand() == "tesla")
    enable_openpilot.set_enabled(lambda: not ui_state.engaged)
    always_on_dm_toggle.set_enabled(not ui_state.params.get_bool("AlwaysOnDMLock"))

    if ui_state.params.get_bool("ShowDebugInfo"):
      gui_app.set_show_touches(True)
      gui_app.set_show_fps(True)

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _update_state(self):
    super()._update_state()

    if ui_state.sm.updated["selfdriveState"]:
      personality = PERSONALITY_TO_INT[ui_state.sm["selfdriveState"].personality]
      if personality != ui_state.personality and ui_state.started:
        self._personality_toggle.set_value(self._personality_toggle._options[personality])
      ui_state.personality = personality

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def scroll_to_set_speed_assist(self):
    self._scroller._layout()
    w = self._ssa_toggle
    self._scroller.scroll_to((w.rect.x + w.rect.width / 2) - (self._rect.x + self._rect.width / 2), smooth=True)

  def scroll_to_mads(self):
    self._scroller._layout()
    w = self._mads_btn
    self._scroller.scroll_to((w.rect.x + w.rect.width / 2) - (self._rect.x + self._rect.width / 2), smooth=True)
    w.trigger_grow_animation()

  @staticmethod
  def _brand() -> str | None:
    return ui_state.CP.brand if ui_state.CP is not None else None

  def _refresh_mads(self):
    brand = self._brand()
    car_flags = ui_state.CP.flags if ui_state.CP is not None else 0
    fingerprint = ui_state.CP.carFingerprint if ui_state.CP is not None else ""
    screen_button = mads.SCREEN_BUTTONS.index(self._mads_screen.value)
    self._mads_visible = mads.visible_options(brand, ui_state.cp_sp_flags, screen_button, car_flags, fingerprint)

  def _on_mads(self, state: bool):
    if state:
      self._mads_btn.set_checked(False)

      def on_confirm():
        ui_state.params.put_bool("Mads", True, block=True)
        self._mads_btn.set_checked(True)
        self._update_toggles()

      gui_app.push_widget(MadsConfirmPage(on_confirm, self._brand()))
    else:
      ui_state.params.put_bool("Mads", False, block=True)
      self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()
    self._initial_cruise_speed.refresh()

    if ui_state.CP is not None:
      self._personality_toggle.set_visible(ui_state.has_longitudinal_control)
    self._ssa_toggle.set_value("" if ui_state.has_longitudinal_control else "needs op long")

    self._mads_brake._load_value()
    self._mads_screen._load_value()
    self._refresh_mads()

    # Refresh toggles from params to mirror external changes
    for key, item in self._refresh_toggles:
      item.set_checked(ui_state.params.get_bool(key))

  def _on_alc(self, state: bool):
    # on waits for the confirm page, off applies at once
    def set_to(on: bool):
      ui_state.params.put_bool("AutoLaneChangeEnabled", on, block=True)
      self._alc_btn.set_checked(on)

    if state:
      self._alc_btn.set_checked(False)
      gui_app.push_widget(AutoLaneChangeConfirmPage(lambda: set_to(True), self._brand()))
    else:
      set_to(False)
