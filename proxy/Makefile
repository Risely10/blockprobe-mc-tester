CXX = g++
CXXFLAGS = -std=c++17 -Wall -Wextra -Werror -O2

BUILD_DIR = build
PROXY_BIN = $(BUILD_DIR)/blockprobe_proxy
TEST_BIN = $(BUILD_DIR)/test_proxy

CORE_SRCS = varint.cpp proxy.cpp
CORE_OBJS = $(patsubst %.cpp,$(BUILD_DIR)/%.o,$(CORE_SRCS))

all: $(PROXY_BIN)

$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

$(BUILD_DIR)/%.o: %.cpp proxy.hpp varint.hpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -c $< -o $@

$(PROXY_BIN): $(CORE_OBJS) main.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(CORE_OBJS) main.cpp

$(TEST_BIN): $(CORE_OBJS) test_proxy.cpp | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -pthread -o $@ $(CORE_OBJS) test_proxy.cpp

test: $(TEST_BIN)
	./$(TEST_BIN)

clean:
	rm -rf $(BUILD_DIR)

.PHONY: all test clean
