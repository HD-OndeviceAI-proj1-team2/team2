# 모든 장치(LED, 부저, 워터펌프, 환풍기)의 공통 설계도
# 이 클래스는 직접 쓰려고 만든 게 아니라, Led, Buzzer, WaterPump, Fan이 물려받으려고(상속) 만든 부모 클래스


class Device:
    """모든 장치가 공통으로 가지는 기능을 모아 둔 부모 클래스"""

    def __init__(self):
        # 장치를 반납(close)했는지 기억하는 변수. 처음에는 반납 전이라 False
        self.closed = False

    def off(self):
        # 장치를 끄는 기능.
        # 장치마다 끄는 방법이 다르므로, 자식 클래스에서 반드시 다시 만들어야 합니다.
        # 자식 클래스에서 만들지 않으면 이 오류가 나서 바로 알 수 있어요.
        raise NotImplementedError("자식 클래스에서 off()를 만들어야 합니다.")

    def status(self):
        # 현재 상태를 딕셔너리로 알려 주는 기능. 이것도 자식 클래스에서 만듭니다.
        raise NotImplementedError("자식 클래스에서 status()를 만들어야 합니다.")

    def release(self):
        # gpiozero 핀을 반납하는 기능. 이것도 자식 클래스에서 만듭니다.
        raise NotImplementedError("자식 클래스에서 release()를 만들어야 합니다.")

    def close(self):
        # 장치를 끄고 핀을 반납합니다. 모든 장치에서 방법이 같으므로 여기서 만들어 둡니다.
        if self.closed:
            return  # 이미 반납했으면 아무것도 하지 않음 (두 번 불러도 안전)

        self.off()
        self.release()
        self.closed = True

    def check_open(self):
        # 반납한 장치를 다시 쓰려고 하면 오류를 냅니다.
        if self.closed:
            raise RuntimeError("이미 반납(close)한 장치는 사용할 수 없습니다.")
