#проверка с помощью нграмм. была ошибка дивижн бай зеро, не смог исправить, на тесте не было 
def _ngramm(string):
    end = set()
    for i in range(0, len(string)- 3):
        end.add(string[i:i+3].lower())
    return end
def check(user_str, model_anss:list):
    user_ng = _ngramm(user_str)
    best = ["", 0]
    for ans in model_anss:
        t = _ngramm(ans)
        if t is None or len(t) <1:
            continue
        print(t)
        t_list = [1 if k in user_ng else 0 for k in t]
        a = sum(t_list)
        
        t_list = [t_list, sum(t_list)/ len(t_list)]
        best = max(best, t_list, key=lambda x:x[1])
    return best[1] if best[1] else 0


if __name__ == "__main__":
    print(check("Послезавтра в 11 начало физики", [""]))

        
        
