#include "safety/interlock.h"

namespace torqva {

const char* start_interlock_reason(const StartInterlockInputs& in) {
    (void)in;
    // Fully direct mode: no start interlocks or blockers.
    return nullptr;
}

}  // namespace torqva
