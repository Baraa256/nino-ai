import Gio from 'gi://Gio';

import { Extension } from
  'resource:///org/gnome/shell/extensions/extension.js';

const INTERFACE = `
<node>
  <interface name="org.gnome.Shell.Extensions.NinoDesktop">

    <method name="GetPointer">
      <arg type="s" direction="out" name="result"/>
    </method>

    <method name="ListWorkspaces">
      <arg type="s" direction="out"/>
    </method>

    <method name="SwitchWorkspace">
      <arg type="u" direction="in"/>
      <arg type="s" direction="out"/>
    </method>

    <method name="ListMonitors">
      <arg type="s" direction="out"/>
    </method>

    <method name="MoveToMonitor">
      <arg type="u" direction="in"/>
      <arg type="u" direction="in"/>
      <arg type="s" direction="out"/>
    </method>

    <method name="SetFullscreen">
      <arg type="u" direction="in"/>
      <arg type="b" direction="in"/>
      <arg type="s" direction="out"/>
    </method>

  </interface>
</node>
`;

export default class NinoDesktop extends Extension {
  enable() {
    this._dbus = Gio.DBusExportedObject.wrapJSObject(
      INTERFACE,
      this
    );

    this._dbus.export(
      Gio.DBus.session,
      '/org/gnome/Shell/Extensions/NinoDesktop'
    );
  }

  disable() {
    this._dbus?.unexport();
    this._dbus = null;
  }

  _getWindow(id) {
    const window = global.get_window_actors()
      .map(actor => actor.meta_window)
      .find(window => window.get_id() === id);

    if (!window)
      throw new Error('Window not found');

    return window;
  }

  ListWorkspaces() {
    const manager = global.workspace_manager;
    const active = manager.get_active_workspace_index();
    const workspaces = [];

    for (let i = 0; i < manager.n_workspaces; i++) {
      workspaces.push({
        index: i,
        active: i === active
      });
    }

    return JSON.stringify(workspaces);
  }

  SwitchWorkspace(index) {
    const workspace = global.workspace_manager
      .get_workspace_by_index(index);

    if (!workspace)
      throw new Error('Workspace not found');

    workspace.activate(global.get_current_time());

    return JSON.stringify({
      workspace: index,
      status: 'requested'
    });
  }

  ListMonitors() {
    const display = global.display;
    const monitors = [];

    for (let i = 0; i < display.get_n_monitors(); i++) {
      const rect = display.get_monitor_geometry(i);

      monitors.push({
        index: i,
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height,
        primary: i === display.get_primary_monitor()
      });
    }

    return JSON.stringify(monitors);
  }

  MoveToMonitor(windowId, monitorIndex) {
    const window = this._getWindow(windowId);

    if (monitorIndex >= global.display.get_n_monitors())
      throw new Error('Monitor not found');

    window.move_to_monitor(monitorIndex);

    return JSON.stringify({
      window: String(windowId),
      monitor: monitorIndex,
      status: 'requested'
    });
  }

  SetFullscreen(windowId, enabled) {
    const window = this._getWindow(windowId);

    if (enabled)
      window.make_fullscreen();
    else
      window.unmake_fullscreen();

    return JSON.stringify({
      window: String(windowId),
      fullscreen: enabled,
      status: 'requested'
    });
  }

  GetPointer() {
    const [x, y] = global.get_pointer();

    return JSON.stringify({
      x: x,
      y: y
    });
  }
}