#include <libei.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <stdbool.h>
#include <math.h>
#include <poll.h>
#include <unistd.h>
#include <linux/input-event-codes.h>

#define MAX_DEVICES 64

static struct ei_device *devices[MAX_DEVICES];
static uint32_t sequence = 0;
static struct ei_device *held_buttons[3];
static struct ei_device *held_keys[KEY_MAX + 1];

static void add_device(struct ei_device *device) {
  for (int i = 0; i < MAX_DEVICES; i++) {
    if (devices[i] == device)
      return;
  }

  for (int i = 0; i < MAX_DEVICES; i++) {
    if (!devices[i]) {
      devices[i] = ei_device_ref(device);
      ei_device_start_emulating(device, ++sequence);
      return;
    }
  }
}

static void remove_device(struct ei_device *device) {
  for (int i = 0; i < 3; i++) {
    if (held_buttons[i] == device)
      held_buttons[i] = NULL;
  }

  for (int i = 0; i <= KEY_MAX; i++) {
    if (held_keys[i] == device)
      held_keys[i] = NULL;
  }

  for (int i = 0; i < MAX_DEVICES; i++) {
    if (devices[i] == device) {
      ei_device_unref(devices[i]);
      devices[i] = NULL;
    }
  }
}

static bool process_events(struct ei *ei) {
  struct ei_event *event;

  ei_dispatch(ei);

  while ((event = ei_get_event(ei))) {
    switch (ei_event_get_type(event)) {

      case EI_EVENT_SEAT_ADDED: {
        struct ei_seat *seat = ei_event_get_seat(event);

        if (ei_seat_has_capability(
              seat, EI_DEVICE_CAP_POINTER)) {
          ei_seat_bind_capabilities(
            seat, EI_DEVICE_CAP_POINTER, NULL
          );
        }

        if (ei_seat_has_capability(
              seat, EI_DEVICE_CAP_POINTER_ABSOLUTE)) {
          ei_seat_bind_capabilities(
            seat, EI_DEVICE_CAP_POINTER_ABSOLUTE, NULL
          );
        }

        if (ei_seat_has_capability(
              seat, EI_DEVICE_CAP_BUTTON)) {
          ei_seat_bind_capabilities(
            seat, EI_DEVICE_CAP_BUTTON, NULL
          );
        }

        if (ei_seat_has_capability(
              seat, EI_DEVICE_CAP_SCROLL)) {
          ei_seat_bind_capabilities(
            seat, EI_DEVICE_CAP_SCROLL, NULL
          );
        }

        if (ei_seat_has_capability(
              seat, EI_DEVICE_CAP_KEYBOARD)) {
          ei_seat_bind_capabilities(
            seat, EI_DEVICE_CAP_KEYBOARD, NULL
          );
        }

        break;
      }

      case EI_EVENT_DEVICE_RESUMED:
        add_device(ei_event_get_device(event));
        break;

      case EI_EVENT_DEVICE_PAUSED:
      case EI_EVENT_DEVICE_REMOVED:
        remove_device(ei_event_get_device(event));
        break;

      case EI_EVENT_DISCONNECT:
        ei_event_unref(event);
        return false;

      default:
        break;
    }

    ei_event_unref(event);
  }

  return true;
}

static bool move_pointer(
  struct ei *ei,
  char mode,
  double x,
  double y
) {
  for (int i = 0; i < MAX_DEVICES; i++) {
    struct ei_device *device = devices[i];

    if (!device)
      continue;

    if (mode == 'R' &&
        ei_device_has_capability(
          device, EI_DEVICE_CAP_POINTER)) {

      ei_device_pointer_motion(device, x, y);
      ei_device_frame(device, ei_now(ei));

      return true;
    }

    if (mode == 'A' &&
        ei_device_has_capability(
          device, EI_DEVICE_CAP_POINTER_ABSOLUTE) &&
        ei_device_get_region_at(device, x, y)) {

      ei_device_pointer_motion_absolute(device, x, y);
      ei_device_frame(device, ei_now(ei));

      return true;
    }
  }

  return false;
}

static int button_index(uint32_t button) {
  switch (button) {
    case BTN_LEFT:
      return 0;

    case BTN_RIGHT:
      return 1;

    case BTN_MIDDLE:
      return 2;

    default:
      return -1;
  }
}

static const char *mouse_button(
  struct ei *ei,
  uint32_t button,
  bool pressed
) {
  int index = button_index(button);

  if (index == -1)
    return "INVALID";

  if (pressed) {
    if (held_buttons[index])
      return "ALREADY_PRESSED";

    for (int i = 0; i < MAX_DEVICES; i++) {
      struct ei_device *device = devices[i];

      if (!device)
        continue;

      if (!ei_device_has_capability(
            device, EI_DEVICE_CAP_BUTTON))
        continue;

      ei_device_button_button(
        device, button, true
      );

      ei_device_frame(device, ei_now(ei));

      held_buttons[index] = device;

      return "OK";
    }

    return "UNAVAILABLE";
  }

  struct ei_device *device = held_buttons[index];

  if (!device)
    return "NOT_PRESSED";

  ei_device_button_button(
    device, button, false
  );

  ei_device_frame(device, ei_now(ei));

  held_buttons[index] = NULL;

  return "OK";
}

static bool scroll_pointer(
  struct ei *ei,
  int32_t x,
  int32_t y
) {
  for (int i = 0; i < MAX_DEVICES; i++) {
    struct ei_device *device = devices[i];

    if (!device)
      continue;

    if (!ei_device_has_capability(
          device, EI_DEVICE_CAP_SCROLL))
      continue;

    ei_device_scroll_discrete(device, x, y);
    ei_device_frame(device, ei_now(ei));

    return true;
  }

  return false;
}

static const char *keyboard_key(
  struct ei *ei,
  uint32_t key,
  bool pressed
) {
  if (key == 0 || key > KEY_MAX)
    return "INVALID";

  if (pressed) {
    if (held_keys[key])
      return "ALREADY_PRESSED";

    for (int i = 0; i < MAX_DEVICES; i++) {
      struct ei_device *device = devices[i];

      if (!device)
        continue;

      if (!ei_device_has_capability(
            device, EI_DEVICE_CAP_KEYBOARD))
        continue;

      ei_device_keyboard_key(
        device, key, true
      );

      ei_device_frame(device, ei_now(ei));

      held_keys[key] = device;

      return "OK";
    }

    return "UNAVAILABLE";
  }

  struct ei_device *device = held_keys[key];

  if (!device)
    return "NOT_PRESSED";

  ei_device_keyboard_key(
    device, key, false
  );

  ei_device_frame(device, ei_now(ei));

  held_keys[key] = NULL;

  return "OK";
}

static void release_all_inputs(struct ei *ei) {
  for (int key = KEY_MAX; key > 0; key--) {
    struct ei_device *device = held_keys[key];

    if (!device)
      continue;

    ei_device_keyboard_key(
      device, key, false
    );

    ei_device_frame(device, ei_now(ei));

    held_keys[key] = NULL;
  }

  const uint32_t buttons[] = {
    BTN_LEFT,
    BTN_RIGHT,
    BTN_MIDDLE
  };

  for (int i = 0; i < 3; i++) {
    struct ei_device *device = held_buttons[i];

    if (!device)
      continue;

    ei_device_button_button(
      device, buttons[i], false
    );

    ei_device_frame(device, ei_now(ei));

    held_buttons[i] = NULL;
  }
}

static void print_input_state(void) {
  int keys = 0;
  int buttons = 0;

  for (int i = 1; i <= KEY_MAX; i++) {
    if (held_keys[i])
      keys++;
  }

  for (int i = 0; i < 3; i++) {
    if (held_buttons[i])
      buttons++;
  }

  printf(
    "STATE %d %d\n",
    keys,
    buttons
  );
}

int main(int argc, char **argv) {
  if (argc != 2)
    return 1;

  int fd = atoi(argv[1]);

  struct ei *ei = ei_new_sender(NULL);

  if (!ei)
    return 1;

  ei_configure_name(ei, "Nino AI");

  if (ei_setup_backend_fd(ei, fd) < 0) {
    ei_unref(ei);
    return 1;
  }

  setvbuf(stdout, NULL, _IOLBF, 0);
  setvbuf(stdin, NULL, _IONBF, 0);

  struct pollfd fds[2] = {
    {ei_get_fd(ei), POLLIN, 0},
    {STDIN_FILENO, POLLIN, 0}
  };

  char line[256];

  while (process_events(ei)) {
    if (poll(fds, 2, -1) < 0)
      break;

    if ((fds[0].revents & POLLIN) &&
        !process_events(ei))
      break;

    if (fds[0].revents & (POLLERR | POLLHUP))
      break;

    if (fds[1].revents & POLLIN) {
      if (!fgets(line, sizeof(line), stdin))
        break;

      char mode;
      double x, y;

      if (sscanf(line, " %c %lf %lf",
                 &mode, &x, &y) != 3 ||
          !isfinite(x) ||
          !isfinite(y)) {
        puts("INVALID");
        continue;
      }

      switch (mode) {
        case 'A':
        case 'R':
          puts(
            move_pointer(ei, mode, x, y)
              ? "OK"
              : "UNAVAILABLE"
          );
          break;

        case 'B':
          if ((x != BTN_LEFT &&
               x != BTN_RIGHT &&
               x != BTN_MIDDLE) ||
              (y != 0 && y != 1)) {
            puts("INVALID");
            break;
          }

          puts(
            mouse_button(
              ei,
              (uint32_t)x,
              y == 1
            )
          );
          break;

        case 'S':
          if (x < -12000 || x > 12000 ||
              y < -12000 || y > 12000 ||
              trunc(x) != x ||
              trunc(y) != y) {
            puts("INVALID");
            break;
          }

          puts(
            scroll_pointer(
              ei,
              (int32_t)x,
              (int32_t)y
            )
              ? "OK"
              : "UNAVAILABLE"
          );
          break;

          case 'K':
            if (x <= 0 ||
                x > KEY_MAX ||
                trunc(x) != x ||
                (y != 0 && y != 1)) {
              puts("INVALID");
              break;
            }

            puts(
              keyboard_key(
                ei,
                (uint32_t)x,
                y == 1
              )
            );
            break;

        case 'U':
          release_all_inputs(ei);
          puts("OK");
          break;

        case 'Q':
          print_input_state();
          break;

        default:
          puts("INVALID");
          break;
      }
    }

    if (fds[1].revents & (POLLERR | POLLHUP))
      break;
  }

  for (int i = 0; i < MAX_DEVICES; i++) {
    if (devices[i])
      ei_device_unref(devices[i]);
  }

  ei_unref(ei);

  return 0;
}