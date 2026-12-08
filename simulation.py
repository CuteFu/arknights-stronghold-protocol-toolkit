"""Rules shared by the single-player runner, MCP server and offline replays."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Simulation:
    mode: str = 'speed'
    level: int | None = None

    def __post_init__(self):
        if self.mode == 'speed':
            if self.level is not None:
                raise ValueError('speed_has_no_level')
        elif self.mode != 'standard' or type(self.level) is not int or not 1 <= self.level <= 10:
            raise ValueError('expected_standard_level_1_to_10')

    @property
    def id(self):
        return 'mode_single_funny' if self.mode == 'speed' else f'mode_single_{self.level}'

    @property
    def label(self):
        return '极速模拟' if self.mode == 'speed' else f'规程等级{self.level}'

    @property
    def leader(self):
        return 9 if self.mode == 'speed' else 14

    @property
    def core(self):
        return self.level is not None and self.level >= 5

    @property
    def maximum(self):
        return 15 if self.core else self.leader

    def is_leader(self, number):
        return number == self.leader or (self.core and number == 15)

    def info(self):
        return dict(mode=self.mode, level=self.level, mode_id=self.id, leader_round=self.leader,
                    optional_core_round=15 if self.core else None)

    @classmethod
    def from_state(cls, state):
        return cls(state.get('mode') or 'speed', state.get('level'))


SPEED = Simulation()
